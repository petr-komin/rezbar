import math
import re

import pytest

from rezbar.cam.gcode import check_gcode, generate_gcode
from rezbar.cam.machine import MachineConfig
from rezbar.model.commands import AddFeature, CommandStack, CreateGearPair, SetStock
from rezbar.validate.validator import has_errors, validate


@pytest.fixture
def project():
    st = CommandStack()
    st.execute(SetStock({"width": 400, "height": 200, "thickness": 12}))
    st.execute(CreateGearPair(module=4, teeth1=20, teeth2=40, thickness=12, bore1=8, bore2=8))
    st.execute(AddFeature("hole", {"diameter": 3}, 380, 20))
    st.execute(AddFeature("pocket", {"width": 30, "height": 12, "depth": 4, "corner_radius": 2}, 360, 170))
    return st.project


def test_example_is_valid(project):
    issues = validate(project, MachineConfig())
    assert not has_errors(issues), [str(i) for i in issues]


def test_gcode_structure_and_limits(project):
    cfg = MachineConfig()
    text, tp, rep = generate_gcode(project, cfg)
    assert rep.ok, rep.errors
    lines = [l for l in text.splitlines() if not l.startswith("(")]
    body = "\n".join(lines)
    # hlavička: jednotky, G64, vřeteno, prodleva před řezem
    assert "G21" in body and re.search(r"^G64 P", body, re.M)
    i_m3 = lines.index(next(l for l in lines if l.startswith("M3")))
    assert lines[i_m3 + 1].startswith("G4 P")
    first_cut = next(i for i, l in enumerate(lines) if re.match(r"G[123] .*Z-", l))
    assert first_cut > i_m3 + 1
    assert lines[-3:] == ["M5", "M2", "%"]
    # žádné G0 a žádný posuv nad limitem 900
    assert not re.search(r"^G0\b", body, re.M)
    feeds = [float(f) for f in re.findall(r"F(\d+(?:\.\d+)?)", body)]
    assert feeds and max(feeds) <= 900
    # kružnice jako G2/G3
    assert re.search(r"^G[23] ", body, re.M)


def test_holes_are_true_arcs(project):
    text, tp, rep = generate_gcode(project, MachineConfig())
    # díra Ø8 frézou Ø3 → dokončovací kružnice poloměru 2.5 jako oblouky
    radii = set()
    pos = [0.0, 0.0]
    for l in text.splitlines():
        m = re.match(r"G([23]) X(\S+) Y(\S+)(?: Z\S+)? I(\S+) J(\S+)", l)
        xy = re.findall(r"([XY])(-?\d+(?:\.\d+)?)", l)
        if m:
            radii.add(round(math.hypot(float(m.group(4)), float(m.group(5))), 3))
        for k, v in xy:
            pos["XY".index(k)] = float(v)
    assert 2.5 in radii


def test_feed_cap_enforced():
    cfg = MachineConfig()
    cfg.materials["soft"].feed = 5000
    cfg.clamp()
    assert cfg.materials["soft"].feed == 900
    bad = "%\nG21 G90\nG1 X10 Y0 Z0 F1500\nG0 X0\n%\n"
    rep = check_gcode(bad, cfg)
    assert not rep.ok
    assert any("F1500" in e for e in rep.errors)
    assert any("G0" in e for e in rep.errors)


def test_out_of_travel_detected():
    cfg = MachineConfig()
    cfg.machine.work_offset = {"X": 0.0, "Y": 0.0, "Z": -20.0}  # známá poloha G54 na stroji
    rep = check_gcode("G1 X900 Y10 Z0 F500\n", cfg)
    assert any("Osa X" in e for e in rep.errors)


def test_unknown_work_offset_checks_span_only():
    cfg = MachineConfig()  # poloha G54 neznámá – nula se nastavuje ručně
    assert check_gcode("G1 X-300 Y-100 Z0 F500\nG1 X300 Y100\n", cfg).ok
    rep = check_gcode("G1 X-500 Y0 Z0 F500\nG1 X500\n", cfg)
    assert any("zdvih osy" in e for e in rep.errors)


def test_tabs_raise_z_on_outline(project):
    text, tp, rep = generate_gcode(project, MachineConfig())
    tab_z = -12 + project.cam.tab_height
    zs = [float(z) for z in re.findall(r"Z(-?\d+(?:\.\d+)?)", text)]
    assert any(abs(z - tab_z) < 1e-6 for z in zs)


def test_lead_in_is_arc(project):
    """Před dokončovacím obrysem nesmí být kolmé najetí – první řezný pohyb v rovině je oblouk."""
    text, tp, rep = generate_gcode(project, MachineConfig())
    for op in tp.operations:
        if op.name.endswith("obrys"):
            moves = op.moves
            idx = next(i for i, m in enumerate(moves) if m.kind == "feed" and m.z < 0)
            nxt = moves[idx + 1]
            assert nxt.kind == "arc"
            break
    else:
        pytest.fail("chybí obrys")


def test_small_gear_module_error():
    st = CommandStack()
    st.execute(AddFeature("gear", {"module": 2, "teeth": 20}, 100, 100))
    issues = validate(st.project, MachineConfig())
    assert has_errors(issues)
    assert any("Mezera" in i.message for i in issues)


def test_comments_have_no_nested_parentheses():
    from rezbar.cam.machine import MachineConfig
    from rezbar.cam.zero import WorkZero
    from rezbar.joints import zubok

    cfg = MachineConfig()
    ta, tb, _ = zubok.gcode({}, cfg, "x", WorkZero("LF", "top", True))
    for text in (ta, tb):
        assert check_gcode(text, cfg, check_axes=False).errors == []
        for line in text.splitlines():
            if "(" in line:
                c = line[line.index("("):]
                assert c.count("(") == 1, line
    bad = check_gcode("(a (b) c)\nG1 X1 F100\n", cfg, check_axes=False)
    assert any("vnořená" in e for e in bad.errors)
