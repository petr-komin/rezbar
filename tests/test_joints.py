"""Prstový spoj, válec a díra: dráha musí být stejná jako v zubok-online.

tests/data/zubok_online_ref.json je G-code vygenerovaný původní JS verzí
(client/src/core/*.js) pro parametry níže.
"""
import json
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
                   drveni=0.1, posuv=300)),
    ("zubok", dict(tloustka_prkna=10, sirka_prkna=120, pocet_zubu=7, hloubka_zubu=10.3, freza=3, krok_vnoreni=0.7,
                   drveni=-0.05, posuv=400)),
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
