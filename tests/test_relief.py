import math

import numpy as np
import pytest

from rezbar.cam.gcode import check_gcode, to_gcode
from rezbar.cam.machine import MachineConfig, Tool
from rezbar.relief import cam as rcam
from rezbar.relief import heightmap as hm


def _params(**kw):
    p = {s.name: s.default for s in hm.SHAPE_PARAMS + hm.PLACE_PARAMS + rcam.CAM_PARAMS}
    p.update(stock_w=60, stock_l=50, stock_t=15, sirka=40, stred_x=30, stred_y=25, rozliseni=0.25, vyska=4)
    p.update(kw)
    return p


def _dome(h=120, w=150):
    yy, xx = np.mgrid[-1:1:complex(h), -1:1:complex(w)]
    d = np.sqrt(np.clip(1 - xx ** 2 - yy ** 2, 0, None)) + 0.05 * np.sin(xx * 25)
    return d.astype(np.float32), (xx ** 2 + yy ** 2 < 0.85).astype(np.float32)


def test_shape_relief_range_and_fade():
    d, m = _dome()
    p = _params(nabeh=2.0)
    h = hm.shape_relief(d, m, 40 / d.shape[1], p)
    assert h.min() >= 0 and h.max() == pytest.approx(1.0, abs=0.02)
    assert h[m < 0.5].max() == 0.0  # mimo motiv rovina pozadí
    assert h[0, :].max() == 0.0


def test_place_rotation_and_region():
    d, m = _dome()
    p = _params(natoceni=90)
    s = hm.place(hm.shape_relief(d, m, 40 / d.shape[1], p), p, "rect", 4)
    assert s.z.min() == pytest.approx(-4, abs=1e-4)
    assert s.z.max() <= 0
    x0, x1, y0, y1 = s.region_bounds()
    # otočeno o 90°: oblast je ve Y širší (40 + 2·okraj) než v X (32 + 2·okraj)
    assert (y1 - y0) > (x1 - x0)
    assert not s.warnings


@pytest.mark.parametrize("kind", ["flat", "ball"])
def test_tip_surface_matches_brute_force(kind):
    rng = np.random.default_rng(1)
    z = -rng.random((14, 17)).astype(np.float32) * 3
    t = Tool("T", "t", kind, 1.6, 10)
    res = 0.25
    tip = rcam.tip_surface(z, res, t)
    R = t.radius
    k = int(R / res)
    for iy in range(z.shape[0]):
        for ix in range(z.shape[1]):
            best = -np.inf
            for dy in range(-k, k + 1):
                for dx in range(-k, k + 1):
                    r = math.hypot(dx, dy) * res
                    if r > R + 1e-9:
                        continue
                    yy, xx = iy + dy, ix + dx
                    v = z[yy, xx] if 0 <= yy < z.shape[0] and 0 <= xx < z.shape[1] else 0.0
                    lift = R - math.sqrt(R * R - r * r) if kind == "ball" else 0.0
                    best = max(best, v - lift)
            assert tip[iy, ix] == pytest.approx(best, abs=1e-5)


def _surf():
    d, m = _dome()
    p = _params()
    return hm.place(hm.shape_relief(d, m, 40 / d.shape[1], p), p, "ellipse", 5), p


def _sample(tp):
    """Body drah (i mezi koncovými body) jako (x, y, z) pro řezné pohyby."""
    pos = tp.start
    for mv in tp.all_moves():
        n = max(2, int(math.dist(pos[:2], (mv.x, mv.y)) / 0.1) + 1)
        for i in range(n):
            t = i / (n - 1)
            yield (pos[0] + (mv.x - pos[0]) * t, pos[1] + (mv.y - pos[1]) * t, pos[2] + (mv.z - pos[2]) * t)
        pos = (mv.x, mv.y, mv.z)


def _at(s, grid, x, y):
    """Bilineárně interpolovaná hodnota mřížky (mimo mřížku 0 = horní plocha)."""
    from scipy import ndimage

    return float(ndimage.map_coordinates(grid, [[(y - s.y0) / s.res], [(x - s.x0) / s.res]], order=1,
                                         mode="constant", cval=0.0)[0])


def test_finish_never_gouges_and_rough_leaves_allowance():
    s, p = _surf()
    cfg = MachineConfig()
    rough, ball = cfg.tool("T2"), cfg.tool("T3")
    job = rcam.plan(s, rough, ball, p, cfg)
    assert job.rough is not None
    # dokončení: hrot nikdy pod dráhou hrotu kulové frézy (ta už zaručuje, že nepodřízne povrch)
    tip_b = rcam.tip_surface(s.z, s.res, ball)
    worst = min(z - _at(s, tip_b, x, y) for x, y, z in _sample(job.finish))
    assert worst > -0.01
    # hrubování: válcová fréza nikde blíž než přídavek
    tip_f = rcam.tip_surface(s.z, s.res, rough)
    worst = min(z - (_at(s, tip_f, x, y) + p["pridavek"]) for x, y, z in _sample(job.rough))
    assert worst > -0.03
    # simulace: kulová fréza nepodřízne požadovaný povrch
    sim = rcam.machined_surface(job.tip_finish, s.res, ball)
    assert float((s.z - sim).max()) < 1e-4
    assert job.scallop < 0.02


def test_relief_gcode_passes_checks():
    s, p = _surf()
    cfg = MachineConfig()
    job = rcam.plan(s, cfg.tool("T2"), cfg.tool("T3"), p, cfg)
    for tp in (job.rough, job.finish):
        text = to_gcode(tp, cfg, "reliéf (test)")
        rep = check_gcode(text, cfg, check_axes=False)
        assert rep.ok, rep.errors[:3]
        assert rep.max_feed <= cfg.machine.max_feed
        assert "G0 " not in text


def test_model_dir_from_env_and_file(tmp_path, monkeypatch):
    import json

    from rezbar.relief import depth

    monkeypatch.delenv("REZBAR_MODELS", raising=False)
    f = tmp_path / "paths.json"
    monkeypatch.setattr(depth, "PATHS_FILE", f)
    assert depth.model_dir() is None
    f.write_text(json.dumps({"models": str(tmp_path / "m")}))
    assert depth.model_dir() == tmp_path / "m"
    monkeypatch.setenv("REZBAR_MODELS", str(tmp_path / "env"))
    assert depth.model_dir() == tmp_path / "env"
