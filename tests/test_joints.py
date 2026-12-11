"""Prstový spoj, válec a díra: dráha musí být stejná jako v zubok-online.

tests/data/zubok_online_ref.json je G-code vygenerovaný původní JS verzí
(client/src/core/*.js) pro parametry níže.
"""
import json
import math
import re
from pathlib import Path

import pytest

from rezbar.cam.gcode import check_gcode
from rezbar.cam.machine import MachineConfig
from rezbar.cam.zero import WorkZero
from rezbar.joints import kruh, zubok

REF = json.loads((Path(__file__).parent / "data" / "zubok_online_ref.json").read_text())
CASES = [
    ("zubok", dict(tloustka_prkna=12, sirka_prkna=28, pocet_zubu=6, hloubka_zubu=5, freza=4, krok_vnoreni=2,
                   drveni=0.1, posuv=300, nova_draha=False)),
    ("zubok", dict(tloustka_prkna=10, sirka_prkna=120, pocet_zubu=7, hloubka_zubu=10.3, freza=3, krok_vnoreni=0.7,
                   drveni=-0.05, posuv=400, nova_draha=False)),
    ("valec", dict(prumer_valce=33.3, hloubka_vnoreni=5.25, freza=3, krok_vnoreni=0.7, posuv=200)),
    ("dira", dict(prumer_diry=8.5, hloubka_vnoreni=12.3, freza=6, krok_vnoreni=1.1, posuv=200)),
]
_W = re.compile(r"([A-Z])\s*(-?\d+(?:\.\d*)?)")


def endpoints(text):
    """Koncové body pohybů (druh, X, Y, Z) bez nulových pohybů a bez zvednutí na Z10 (navíc v rezbaru)."""
    pos = {"X": 0.0, "Y": 0.0, "Z": None}
    mode, out = None, []
    for raw in text.splitlines():
        line = re.sub(r"\(.*?\)", "", raw).strip().upper()
        words = _W.findall(line)
        g = [float(v) for k, v in words if k == "G"]
        for gg in g:
            if gg in (0, 1, 2, 3):
                mode = int(gg)
        v = {k: float(x) for k, x in words if k in "XYZ"}
        if not v or mode is None:
            continue
        new = {**pos, **v}
        if new != pos:
            kind = {2: "cw", 3: "ccw"}.get(mode, "lin")
            out.append((kind, round(new["X"], 3), round(new["Y"], 3), round(new["Z"], 3)))
        pos = new
    out = [e for e in out if not (e[0] == "lin" and e[3] == 10.0)]
    return out[1:] if out and out[0] == ("lin", 0.0, 0.0, 4.0) else out


@pytest.mark.parametrize("i", range(len(CASES)))
def test_same_path_as_zubok_online(i):
    kind, p = CASES[i]
    cfg = MachineConfig()
    mine = list(zubok.gcode(p, cfg)[:2]) if kind == "zubok" else [kruh.gcode(kind, p, cfg)[0]]
    assert len(mine) == len(REF[i])
    for ours, ref in zip(mine, REF[i]):
        assert endpoints(ours) == endpoints(ref)
        rep = check_gcode(ours, cfg, check_axes=False)
        assert rep.ok, rep.errors
        assert "G0 " not in ours and rep.max_feed <= cfg.machine.max_feed


def test_zubok_zero_moves_program():
    cfg = MachineConfig()
    p = CASES[0][1]
    a0, _, _ = zubok.gcode(p, cfg)
    a1, _, res = zubok.gcode(p, cfg, zero=WorkZero("LF", "top", False))  # nula přímo na rohu prkna
    e0, e1 = endpoints(a0), endpoints(a1)
    r = res.a.tool.radius
    assert len(e0) == len(e1)
    assert all(abs(x1 - (x0 - r)) < 1e-3 and abs(y1 - (y0 - r)) < 1e-3 for (_, x0, y0, _), (_, x1, y1, _) in
               zip(e0, e1) if (x0, y0) != (0, 0))


def test_kruh_zero_at_corner_with_touch():
    cfg = MachineConfig()
    text, _ = kruh.gcode("dira", dict(prumer_diry=20, freza=4), cfg, zero=WorkZero("LF", "top", True),
                         center=(30, 25))
    # střed 30/25 mm od hran + poloměr frézy (nula o r za hranou), dráha R8
    assert "G3 X24 Y27 I-8 J0" in text
    assert "levý přední roh" in text


def test_zubok_tool_too_big():
    errors, _ = zubok.check(dict(sirka_prkna=20, pocet_zubu=10, freza=4), MachineConfig())
    assert errors


def test_project_zero_shifts_gcode():
    from rezbar.cam.gcode import generate_gcode
    from rezbar.model.commands import AddFeature, CommandStack, SetCam

    st = CommandStack()
    st.execute(AddFeature("hole", x=50, y=40, params={"diameter": 10}))
    t0, tp, _ = generate_gcode(st.project)
    st.execute(SetCam({"zero_xy": "CC", "zero_z": "bottom"}))
    t1, tp1, _ = generate_gcode(st.project)
    s = st.project.stock
    assert "střed, Z0 = spodní plocha" in t1
    # stejný bod díry: X50 → X50 − šířka/2, Z se zvedne o tloušťku
    xs0 = [float(m) for m in re.findall(r"G1 X(-?[\d.]+) Y", t0)]
    xs1 = [float(m) for m in re.findall(r"G1 X(-?[\d.]+) Y", t1)]
    assert len(xs0) == len(xs1)
    assert all(abs(b - (a - s.width / 2)) < 1e-3 for a, b in zip(xs0, xs1))
    with pytest.raises(Exception):
        st.execute(SetCam({"zero_xy": "XX"}))


def test_zubok_yml_roundtrip(tmp_path):
    from rezbar.cam.zero import WorkZero

    params = dict(zubok.DEFAULTS, pocet_zubu=9, drveni=0.05, freza=3)
    zero = WorkZero("RF", "top", True)
    f = tmp_path / "spoj.yml"
    zubok.save_yml(f, params, "bady", zero, "pasy")
    data = zubok.load_yml(f)
    assert data.pop("_metoda") == "pasy"
    assert data.pop("nazev") == "bady"
    assert data.pop("_zero") == zero
    assert zubok.coerce(data) == zubok.coerce(params)


def _segments(tp):
    pos = tp.start
    for mv in tp.all_moves():
        yield pos, (mv.x, mv.y, mv.z), mv
        pos = (mv.x, mv.y, mv.z)


def _points(a, b, mv, n=50):
    """Body na pohybu z a do b (u oblouku po kružnici)."""
    import numpy as np

    if mv.kind != "arc":
        for t in np.linspace(0, 1, n):
            yield a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        return
    r = math.hypot(a[0] - mv.cx, a[1] - mv.cy)
    a0 = math.atan2(a[1] - mv.cy, a[0] - mv.cx)
    a1 = math.atan2(b[1] - mv.cy, b[0] - mv.cx)
    sweep = (a1 - a0) % (2 * math.pi) if not mv.cw else -((a0 - a1) % (2 * math.pi))
    if abs(sweep) < 1e-9:
        sweep = -2 * math.pi if mv.cw else 2 * math.pi
    for t in np.linspace(0, 1, n):
        yield mv.cx + r * math.cos(a0 + sweep * t), mv.cy + r * math.sin(a0 + sweep * t)


@pytest.mark.parametrize("metoda", ["pasy", "trochoida"])
@pytest.mark.parametrize("opts", [dict(), dict(dve_strany=False), dict(naprazdno=False, kroky_dok=2, vrstvy=2),
                                  dict(sirka_rezu=4.12, drveni=-0.1, pridavek=0.3, pocet_zubu=5, zaber=0.6),
                                  dict(sousledne=False, prken=1), dict(dok_dve_strany=True)])
def test_new_path_stays_in_slots_and_plunges_outside(opts, metoda):
    p = dict(tloustka_prkna=12, sirka_prkna=42, pocet_zubu=6, hloubka_zubu=10, freza=4, krok_vnoreni=0.8)
    p.update(opts)
    cfg = MachineConfig()
    res = zubok.generate(p, cfg, metoda)
    x0, x1, y0, y1, zb, _ = res.board
    if metoda == "trochoida":
        assert any(mv.kind == "arc" for mv in res.a.all_moves())
    for tp, slots in ((res.a, res.slots_a), (res.b, res.slots_b)):
        r = tp.tool.radius
        assert r == pytest.approx(zubok.cut_diameter(zubok.coerce(p)) / 2)
        reached = {s: [False, False] for s in slots}
        for a, b, mv in _segments(tp):
            if b[2] < a[2] - 1e-9 and b[2] < 0:  # sjezd dolů jen mimo prkno
                assert b[1] < y0 - r or b[1] > y1 + r
            if max(a[2], b[2]) >= 0:
                continue
            for x, y in _points(a, b, mv):
                if y0 - r < y < y1 + r:  # fréza zasahuje do prkna
                    s = next(s for s in slots if s[0] - 1e-6 <= x - r and x + r <= s[1] + 1e-6)
                    if abs(x - r - s[0]) < 1e-6 and min(a[2], b[2]) <= zb + 1e-6:
                        reached[s][0] = True
                    if abs(x + r - s[1]) < 1e-6 and min(a[2], b[2]) <= zb + 1e-6:
                        reached[s][1] = True
        for (s0, s1), (l, rr) in reached.items():  # vnitřní stěny dojeté na plnou hloubku
            assert l or s0 < x0, (s0, s1)
            assert rr or s1 > x1, (s0, s1)
        rep = check_gcode(zubok.gcode(p, cfg, metoda=metoda)[0], cfg, check_axes=False)
        assert rep.ok, rep.errors[:3]


@pytest.mark.parametrize("sousledne", [True, False])
def test_new_path_finish_direction_when_one_sided(sousledne):
    """M3 = po směru hodin shora; sousledně uvnitř drážky = proti směru hodin: pravá stěna +Y, levá −Y."""
    p = dict(tloustka_prkna=12, sirka_prkna=42, pocet_zubu=6, hloubka_zubu=10, freza=4, dve_strany=False,
             naprazdno=False, sousledne=sousledne)
    res = zubok.generate(p, MachineConfig())
    sg = 1 if sousledne else -1
    seen = set()
    r = res.a.tool.radius
    for op in res.a.operations:
        if "dokončení" not in op.name:
            continue
        s0, s1 = next(s for s in res.slots_a if op.name.startswith(f"drážka {res.slots_a.index(s) + 1}:"))
        pos = None
        for mv in op.moves:
            if pos and mv.y != pos[1] and mv.x == pos[0]:
                if abs(mv.x - r - s0) < 1e-6:
                    assert sg * (mv.y - pos[1]) < 0  # levá stěna sousledně −Y
                    seen.add("L")
                if abs(mv.x + r - s1) < 1e-6:
                    assert sg * (mv.y - pos[1]) > 0  # pravá stěna sousledně +Y
                    seen.add("R")
            pos = (mv.x, mv.y, mv.z)
    assert seen == {"L", "R"}


def test_trochoid_loops_are_ccw_and_use_full_depth():
    p = dict(tloustka_prkna=12, sirka_prkna=42, pocet_zubu=6, freza=4)
    res = zubok.generate(p, MachineConfig(), "trochoida")
    arcs = [mv for mv in res.a.all_moves() if mv.kind == "arc"]
    assert arcs and all(not mv.cw for mv in arcs)  # G3 = sousledně uvnitř drážky
    assert {round(mv.z, 6) for mv in arcs} == {-12.5}  # jedna vrstva = celá hloubka zubu
    res2 = zubok.generate(dict(p, vrstvy=3), MachineConfig(), "trochoida")
    assert len({round(mv.z, 6) for mv in res2.a.all_moves() if mv.kind == "arc"}) == 3


@pytest.mark.parametrize("metoda", ["pasy", "trochoida"])
def test_roughing_never_exits_a_face_through_material(metoda):
    """Hrubování ze dvou stran: z plochy prkna se vyjíždí jen zpět vlastní vyfrézovanou stopou."""
    res = zubok.generate(dict(tloustka_prkna=12, sirka_prkna=42, pocet_zubu=6, freza=4), MachineConfig(), metoda)
    _, _, y0, y1, _, _ = res.board
    for op in res.a.operations:
        if "hrubování" not in op.name:
            continue
        prev, pos = None, None
        for mv in op.moves:
            b = (mv.x, mv.y, mv.z)
            if pos and mv.kind != "arc" and b[2] < 0 and b[0] == pos[0] and b[1] != pos[1]:
                inside = y0 < pos[1] < y1
                outside = not (y0 - 1e-9 <= b[1] <= y1 + 1e-9)
                if inside and outside:  # výjezd z plochy: předtím musel být vjezd stejnou stopou
                    assert prev is not None and prev[0] == pos[0] or any(
                        m.kind == "arc" for m in op.moves), (op.name, pos, b)
                    if metoda == "pasy":
                        assert prev[1] == b[1] or (y0 < prev[1] < y1) is False
            prev, pos = pos, b


def test_cutting_data_trochoid():
    cfg = MachineConfig()
    base = dict(sirka_prkna=42, pocet_zubu=6, freza=4, posuv_hrub=800, otacky=18000, brity=2)
    c = zubok.cutting_data(base, cfg)
    assert c.fz == pytest.approx(800 / (18000 * 2))
    assert 0 < c.hex <= c.fz + 1e-12
    assert 0 < c.angle < 180
    wider = zubok.cutting_data(dict(base, zaber=1.5), cfg)
    assert wider.advance > c.advance and wider.angle > c.angle
    assert any("tenká" in w for w in c.warnings)
    one = zubok.cutting_data(dict(base, brity=1, otacky=12000), cfg)
    assert one.hex > 2 * c.hex and not any("tenká" in w for w in one.warnings)
    assert zubok.cutting_data(dict(base, vylozeni=30), cfg).deflection > c.deflection
