"""Z prvků projektu deterministicky postaví umístěnou 2D geometrii.

Výsledek slouží CAMu (dráhy), validátoru i stavbě 3D tělesa v CadQuery.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from shapely.geometry import Point as SPoint, Polygon, box
from shapely import affinity
from shapely.geometry.polygon import orient

from .gear import GearDims, gear_outline
from .geom2d import Path2D, circle_path, fit_segments, rotate_translate, Arc, Line


@dataclass
class Circle:
    cx: float
    cy: float
    r: float

    @property
    def d(self) -> float:
        return 2 * self.r

    def polygon(self) -> Polygon:
        return SPoint(self.cx, self.cy).buffer(self.r, quad_segs=64)


@dataclass
class Profile:
    """Uzavřený obrys: přesná dráha (úsečky/oblouky) + shapely polygon."""

    path: Path2D
    polygon: Polygon


@dataclass
class FeatureGeometry:
    feature_id: str
    kind: str  # "part" | "hole" | "pocket"
    outline: Profile | None = None  # vnější obrys vyřezávaného dílu
    thickness: float = 0.0
    holes: list[Circle] = field(default_factory=list)  # kruhové otvory (průchozí nebo do hloubky)
    hole_depth: float = 0.0  # 0 = průchozí
    cutouts: list[Profile] = field(default_factory=list)  # nekruhové výřezy / kapsy
    cut_depth: float = 0.0  # hloubka kapsy, 0 = průchozí

    def footprint(self) -> Polygon:
        if self.outline is not None:
            return self.outline.polygon
        polys = [c.polygon() for c in self.holes] + [c.polygon for c in self.cutouts]
        from shapely.ops import unary_union
        return unary_union(polys)


def _profile_from_points(pts, tol: float = 0.003) -> Profile:
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = poly.buffer(0)
    path = fit_segments(pts, closed=True, tol=tol)
    return Profile(path, poly)


def rounded_rect_path(w: float, h: float, r: float) -> Path2D:
    """Obdélník se středem v počátku, rohy jako přesné oblouky (CCW)."""
    r = max(0.0, min(r, w / 2 - 1e-6, h / 2 - 1e-6))
    x0, x1, y0, y1 = -w / 2, w / 2, -h / 2, h / 2
    if r <= 1e-9:
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        return Path2D([Line(pts[i], pts[(i + 1) % 4]) for i in range(4)])
    segs = [
        Line((x0 + r, y0), (x1 - r, y0)),
        Arc((x1 - r, y0), (x1, y0 + r), (x1 - r, y0 + r), False),
        Line((x1, y0 + r), (x1, y1 - r)),
        Arc((x1, y1 - r), (x1 - r, y1), (x1 - r, y1 - r), False),
        Line((x1 - r, y1), (x0 + r, y1)),
        Arc((x0 + r, y1), (x0, y1 - r), (x0 + r, y1 - r), False),
        Line((x0, y1 - r), (x0, y0 + r)),
        Arc((x0, y0 + r), (x0 + r, y0), (x0 + r, y0 + r), False),
    ]
    return Path2D([s for s in segs if s.length > 1e-9])


def _place(path: Path2D, x: float, y: float, rot_deg: float) -> Profile:
    fn = rotate_translate(math.radians(rot_deg), x, y)
    p = path.transformed(fn)
    return Profile(p, Polygon(p.sample(0.2)))


def _place_circle(cx, cy, r, x, y, rot_deg) -> Circle:
    fn = rotate_translate(math.radians(rot_deg), x, y)
    px, py = fn((cx, cy))
    return Circle(px, py, r)


_gear_cache: dict[tuple, Path2D] = {}


def _cached(key, make):
    if key not in _gear_cache:
        _gear_cache[key] = make()
        if len(_gear_cache) > 64:
            _gear_cache.pop(next(iter(_gear_cache)))
    return _gear_cache[key]


def gear_local_path(module: float, teeth: int, pressure_angle: float, tool_r: float = 0.0) -> Path2D:
    """Obrys kola. S `tool_r` > 0 tvar po frézování: kulatá fréza nevyrobí ostrý vnitřní
    roh u paty zubu, zůstane v něm zaoblení o poloměru frézy (morfologické uzavření)."""
    key = (round(module, 6), int(teeth), round(pressure_angle, 6))
    design = _cached(key, lambda: fit_segments(gear_outline(GearDims(module, teeth, pressure_angle)),
                                               closed=True, tol=0.003))
    if tool_r <= 0:
        return design
    return _cached(key + (round(tool_r, 6),), lambda: _closing(design, tool_r, int(teeth)))


def _closing(path: Path2D, r: float, teeth: int) -> Path2D:
    """Co z obrysu kola zbude, když ho z vnější strany obejede kulatá fréza o poloměru r.

    Počítá se jen jedna rozteč (zub 0 mezi středy sousedních mezer) a ta se otočí
    na všechny zuby – obrys je periodický a prokládání oblouky je tak z-krát rychlejší.
    """
    from shapely.geometry import LineString

    poly = Polygon(path.sample(0.1))
    closed = poly.buffer(r, quad_segs=16).buffer(-r, quad_segs=16)
    if not isinstance(closed, Polygon) or closed.is_empty:
        return path
    closed = orient(closed, 1.0)
    ring = list(closed.exterior.coords)[:-1]
    half = math.pi / teeth
    far = 10 * max(math.hypot(x, y) for x, y in ring)

    def boundary(a):
        hit = closed.exterior.intersection(LineString([(0, 0), (far * math.cos(a), far * math.sin(a))]))
        pts = [(g.x, g.y) for g in getattr(hit, "geoms", [hit]) if g.geom_type == "Point"]
        return max(pts, key=lambda q: math.hypot(*q))

    inside = [abs(math.atan2(y, x)) < half - 1e-9 for x, y in ring]
    n = len(ring)
    start = next(i for i in range(n) if inside[i] and not inside[i - 1])
    run = []
    i = start
    while inside[i % n]:
        run.append(ring[i % n])
        i += 1
    pts = [boundary(-half)] + run + [boundary(half)]
    sector = fit_segments(pts, closed=False, tol=0.003)
    segs = []
    for k in range(teeth):
        segs.extend(sector.transformed(rotate_translate(2 * half * k, 0, 0)).segments)
    return Path2D(segs)


def gear_fillet_top(module: float, teeth: int, pressure_angle: float, tool_r: float) -> float:
    """Největší poloměr, kam sahá zaoblení od frézy u paty (0 = fréza nic nezaobluje)."""
    design = Polygon(gear_local_path(module, teeth, pressure_angle).sample(0.02))
    machined = Polygon(gear_local_path(module, teeth, pressure_angle, tool_r).sample(0.02))
    extra = machined.difference(design).buffer(-0.002)
    if extra.is_empty:
        return 0.0
    geoms = list(getattr(extra, "geoms", [extra]))
    return max(math.hypot(x, y) for g in geoms for x, y in g.exterior.coords)


def lightening_layout(module, teeth, bore, count, diameter, radius) -> list[tuple[float, float, float]]:
    if count <= 0 or diameter <= 0:
        return []
    d = GearDims(module, teeth)
    rc = radius if radius > 0 else (bore / 2 + d.root_radius) / 2
    return [(rc * math.cos(2 * math.pi * k / count), rc * math.sin(2 * math.pi * k / count), diameter / 2)
            for k in range(count)]


def feature_geometry(project, f, assembly: bool = False, tool_r: float = 0.0) -> FeatureGeometry:
    """`tool_r` > 0 vrátí tvar, jak ho skutečně vyrobí kulatá fréza (náhled); 0 = návrh."""
    x, y, rot = project.placement(f, assembly)
    p = f.params
    if f.type == "gear":
        local = gear_local_path(float(p["module"]), int(p["teeth"]), float(p["pressure_angle"]), tool_r)
        g = FeatureGeometry(f.id, "part", outline=_place(local, x, y, rot), thickness=float(p["thickness"]))
        if p["bore"] > 0:
            g.holes.append(Circle(x, y, float(p["bore"]) / 2))
        for cx, cy, r in lightening_layout(float(p["module"]), int(p["teeth"]), float(p["bore"]),
                                           int(p["lightening_count"]), float(p["lightening_diameter"]),
                                           float(p["lightening_radius"])):
            g.holes.append(_place_circle(cx, cy, r, x, y, rot))
        return g
    if f.type == "plate":
        local = rounded_rect_path(float(p["width"]), float(p["height"]), float(p["corner_radius"]))
        return FeatureGeometry(f.id, "part", outline=_place(local, x, y, rot), thickness=float(p["thickness"]))
    if f.type == "hole":
        return FeatureGeometry(f.id, "hole", holes=[Circle(x, y, float(p["diameter"]) / 2)],
                               hole_depth=float(p["depth"]))
    if f.type == "pocket":
        local = rounded_rect_path(float(p["width"]), float(p["height"]), float(p["corner_radius"]))
        return FeatureGeometry(f.id, "pocket", cutouts=[_place(local, x, y, rot)], cut_depth=float(p["depth"]))
    raise ValueError(f"Neznámý typ prvku {f.type}")


def project_geometry(project, assembly: bool = False, tool_r: float = 0.0) -> list[FeatureGeometry]:
    return [feature_geometry(project, f, assembly, tool_r) for f in project.features]


def stock_polygon(project) -> Polygon:
    s = project.stock
    return box(0, 0, s.width, s.height)
