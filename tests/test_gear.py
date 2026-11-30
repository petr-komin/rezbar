import math

import pytest
from shapely.geometry import Polygon

from rezbar.geometry.gear import GearDims, center_distance, gear_outline, mesh_rotation
from rezbar.geometry.geom2d import Arc, fit_segments
from rezbar.model.commands import CommandStack, CreateGearPair, UpdateParams
from rezbar.geometry.shapes import feature_geometry


def test_center_distance():
    assert center_distance(4, 20, 40) == pytest.approx(120.0)
    assert center_distance(3, 17, 34) == pytest.approx(76.5)


@pytest.mark.parametrize("m,z", [(3, 12), (4, 20), (4, 40), (2, 60), (5, 17)])
def test_tooth_count_and_radii(m, z):
    d = GearDims(m, z)
    pts = gear_outline(d)
    r = [math.hypot(x, y) for x, y in pts]
    assert max(r) == pytest.approx(d.tip_radius, abs=1e-6)
    assert min(r) == pytest.approx(d.root_radius, abs=1e-6)
    # počet zubů = počet průchodů obrysu hlavovou kružnicí
    tips = 0
    on_tip = False
    for rr in r:
        now = rr > d.tip_radius - 1e-6
        if now and not on_tip:
            tips += 1
        on_tip = now
    assert tips == z
    assert Polygon(pts).is_valid


def test_tooth_thickness_at_pitch_is_half_pitch():
    d = GearDims(4, 20)
    t = 2 * d.half_tooth_angle(d.pitch_radius) * d.pitch_radius
    assert t == pytest.approx(math.pi * 4 / 2, rel=1e-9)


def test_root_gap_rule_module_3_for_3mm_cutter():
    assert GearDims(3, 20).root_gap_chord() > 3.0
    assert GearDims(2, 20).root_gap_chord() < 3.0


@pytest.mark.parametrize("z1,z2,rot1,ang", [(20, 40, 0, 0), (15, 31, 7, 35), (24, 24, -3, 120)])
def test_meshing_gears_do_not_overlap(z1, z2, rot1, ang):
    m = 4
    g1 = Polygon(gear_outline(GearDims(m, z1)))
    g2 = Polygon(gear_outline(GearDims(m, z2)))
    from shapely import affinity
    a = center_distance(m, z1, z2)
    rot2 = mesh_rotation(z1, z2, rot1, ang)
    p1 = affinity.rotate(g1, rot1, origin=(0, 0))
    p2 = affinity.rotate(g2, rot2, origin=(0, 0))
    p2 = affinity.translate(p2, a * math.cos(math.radians(ang)), a * math.sin(math.radians(ang)))
    overlap = p1.intersection(p2).area
    # bez vůle se boky jen dotýkají – překryv jen numerický
    assert overlap < 0.05
    # a kola jsou opravdu v záběru: po malém pootočení se překrývají
    p2b = affinity.rotate(p2, 3, origin=(a * math.cos(math.radians(ang)), a * math.sin(math.radians(ang))))
    assert p1.intersection(p2b).area > 0.5


def test_gear_outline_fits_into_arcs():
    pts = gear_outline(GearDims(4, 20))
    path = fit_segments(pts, closed=True, tol=0.003)
    arcs = [s for s in path.segments if isinstance(s, Arc)]
    assert len(path.segments) < len(pts) / 3
    assert len(arcs) >= 20 * 2  # hlava a pata každého zubu jsou oblouky


def test_gear_pair_command_and_ratio():
    st = CommandStack()
    g1, g2 = st.execute(CreateGearPair(module=4, teeth1=20, teeth2=40, thickness=12, bore1=8, bore2=8))
    p = st.project
    x1, y1, _ = p.placement(p.get(g1), assembly=True)
    x2, y2, _ = p.placement(p.get(g2), assembly=True)
    assert math.hypot(x2 - x1, y2 - y1) == pytest.approx(120.0)
    info = p.summary()["features"][1]["info"]
    assert info["převodový_poměr"].startswith("40:20")
    # v rozložení pro frézování se kola nepřekrývají
    a = feature_geometry(p, p.get(g1)).outline.polygon
    b = feature_geometry(p, p.get(g2)).outline.polygon
    assert a.distance(b) > 3
    # změna počtu zubů posune partnera na novou osovou vzdálenost
    st.execute(UpdateParams(g1, {"teeth": 24}))
    x2, y2, _ = p.placement(p.get(g2), assembly=True)
    assert math.hypot(x2 - x1, y2 - y1) == pytest.approx(4 * 64 / 2)


def test_machined_gear_has_tool_radius_fillet_at_root():
    """Kulatá fréza Ø3 nevyrobí ostrý roh v patě – náhled musí ukázat zaoblení R1,5."""
    from shapely.geometry import Polygon

    from rezbar.geometry.shapes import gear_fillet_top, gear_local_path

    design = Polygon(gear_local_path(4, 20, 20).sample(0.05))
    machined = Polygon(gear_local_path(4, 20, 20, 1.5).sample(0.05))
    ref = design.buffer(1.5, quad_segs=64).buffer(-1.5, quad_segs=64)
    assert machined.is_valid
    assert machined.area > design.area + 10  # v rozích zbyl materiál
    assert machined.exterior.hausdorff_distance(ref.exterior) < 0.01
    # zaoblení sahá nad patní kružnici, ale ne do záběru s hřebenem
    d = GearDims(4, 20)
    top = gear_fillet_top(4, 20, 20, 1.5)
    assert d.root_radius + 1 < top < d.base_radius
    # dráha frézy pro návrh i pro vyrobený tvar je stejná (uzavření je idempotentní vůči ekvidistantě)
    assert design.buffer(1.5).symmetric_difference(machined.buffer(1.5)).area < 0.5
