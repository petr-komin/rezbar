"""2.5D CAM: obrys s kompenzací, kapsa, vrtání, můstky, najetí po oblouku."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from shapely.geometry import LineString, MultiPolygon, Point as SPoint, Polygon
from shapely.geometry.polygon import orient

from ..geometry.geom2d import Arc, Line, Path2D, circle_path, fit_segments
from ..geometry.shapes import Circle, FeatureGeometry, Profile, project_geometry
from .machine import MachineConfig, Tool, load_config

TOL = 0.005


# ------------------------------------------------------------------ pohyby
@dataclass
class Move:
    kind: str  # "rapid" | "feed" | "arc"
    x: float
    y: float
    z: float
    f: float = 0.0
    cx: float = 0.0  # střed oblouku (absolutně)
    cy: float = 0.0
    cw: bool = False


@dataclass
class Operation:
    name: str
    moves: list[Move] = field(default_factory=list)


@dataclass
class Toolpath:
    operations: list[Operation]
    tool: Tool
    start: tuple[float, float, float]
    warnings: list[str] = field(default_factory=list)

    def all_moves(self):
        for op in self.operations:
            yield from op.moves


class _Builder:
    def __init__(self, pos, rapid_feed: float, max_feed: float):
        self.pos = pos
        self.moves: list[Move] = []
        self.rapid_feed = rapid_feed
        self.max_feed = max_feed

    def _f(self, f: float) -> float:
        return min(f, self.max_feed)

    def rapid(self, x=None, y=None, z=None):
        x = self.pos[0] if x is None else x
        y = self.pos[1] if y is None else y
        z = self.pos[2] if z is None else z
        if (x, y, z) != self.pos:
            self.moves.append(Move("rapid", x, y, z, self._f(self.rapid_feed)))
            self.pos = (x, y, z)

    def feed(self, x=None, y=None, z=None, f=0.0):
        x = self.pos[0] if x is None else x
        y = self.pos[1] if y is None else y
        z = self.pos[2] if z is None else z
        if math.dist((x, y, z), self.pos) > 1e-6:
            self.moves.append(Move("feed", x, y, z, self._f(f)))
            self.pos = (x, y, z)

    def arc(self, a: Arc, z: float, f: float):
        self.moves.append(Move("arc", a.p1[0], a.p1[1], z, self._f(f), a.c[0], a.c[1], a.cw))
        self.pos = (a.p1[0], a.p1[1], z)

    def segment(self, s, z: float, f: float):
        if isinstance(s, Arc):
            self.arc(s, z, f)
        else:
            self.feed(s.p1[0], s.p1[1], z, f)


# ------------------------------------------------------------------ geometrie drah
def _left(t):
    return (-t[1], t[0])


def _polys(g) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    if isinstance(g, MultiPolygon):
        return list(g.geoms)
    return [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon)]


def offset_paths(poly: Polygon, offset: float, outside: bool) -> list[Path2D]:
    """Ekvidistanta obrysu pro střed nástroje. Vnější obrys CW, vnitřní CCW (sousledně při M3)."""
    g = poly.buffer(offset, quad_segs=32, join_style="round") if offset else poly
    out = []
    for p in _polys(g):
        p = orient(p, sign=-1.0 if outside else 1.0)
        pts = list(p.exterior.coords)[:-1]
        c = p.centroid
        k = max(range(len(pts)), key=lambda i: (pts[i][0] - c.x) ** 2 + (pts[i][1] - c.y) ** 2)
        pts = pts[k:] + pts[:k]
        out.append(fit_segments(pts, closed=True, tol=TOL))
    return out


def lead_arcs(path: Path2D, radius: float, allowed: Polygon | None, forbidden: Polygon | None):
    """Najetí a odjetí po čtvrtkruhu tangenciálně k dráze, z levé strany (mimo materiál dílu)."""
    r = radius
    while r >= 0.2:
        P = path.start
        t = path.start_tangent()
        n = _left(t)
        C = (P[0] + n[0] * r, P[1] + n[1] * r)
        S = (C[0] - t[0] * r, C[1] - t[1] * r)
        lead_in = Arc(S, P, C, False)
        Pe = path.end
        te = path.end_tangent()
        ne = _left(te)
        Ce = (Pe[0] + ne[0] * r, Pe[1] + ne[1] * r)
        E = (Ce[0] + te[0] * r, Ce[1] + te[1] * r)
        lead_out = Arc(Pe, E, Ce, False)
        pts = [S, lead_in.midpoint(), E, lead_out.midpoint()]
        ok = True
        if allowed is not None:
            ok = all(allowed.covers(SPoint(p)) for p in pts)
        if ok and forbidden is not None:
            ok = not any(forbidden.contains(SPoint(p)) for p in pts)
        if ok:
            return lead_in, lead_out
        r *= 0.5
    return None, None


# ------------------------------------------------------------------ generátor
@dataclass
class CamContext:
    cfg: MachineConfig
    tool: Tool
    thickness: float
    stepdown: float
    feed: float
    finish_feed: float
    plunge: float
    allowance: float
    overcut: float
    clear_z: float
    safe_z: float
    tabs: bool
    tab_count: int
    tab_width: float
    tab_height: float
    spring_pass: bool
    rapid_feed: float = 800.0


def make_context(project, cfg: MachineConfig | None = None) -> CamContext:
    cfg = cfg or load_config()
    tool = cfg.tool(project.cam.tool)
    mat = cfg.material(project.stock.material)
    m = cfg.machine
    cam = project.cam
    return CamContext(
        cfg=cfg, tool=tool, thickness=project.stock.thickness,
        stepdown=max(0.2, round(mat.stepdown_factor * tool.diameter, 3)),
        feed=min(mat.feed, m.max_feed),
        finish_feed=min(mat.feed * cam.finish_feed_factor, m.max_feed),
        plunge=min(mat.plunge, m.max_feed),
        allowance=cam.allowance, overcut=cam.overcut,
        clear_z=m.clearance, safe_z=m.safe_z,
        tabs=cam.tabs, tab_count=cam.tab_count, tab_width=cam.tab_width, tab_height=cam.tab_height,
        spring_pass=cam.spring_pass,
        rapid_feed=min(m.rapid_feed, m.max_feed),
    )


def z_levels(depth: float, step: float) -> list[float]:
    n = max(1, math.ceil(depth / step - 1e-9))
    return [-depth * (i + 1) / n for i in range(n)]


def _tab_intervals(L: float, ctx: CamContext) -> list[tuple[float, float]]:
    if not ctx.tabs:
        return []
    n = ctx.tab_count or max(2, min(8, round(L / 100) + 1))
    w = ctx.tab_width + ctx.tool.diameter
    if n * w > 0.6 * L:
        n = max(1, int(0.6 * L / w))
    out = []
    for k in range(n):
        s = (k + 0.5) * L / n
        out.append((s - w / 2, s + w / 2))
    return out


def _emit_contour(b: _Builder, path: Path2D, z: float, f: float, ctx: CamContext,
                  lead: tuple, tabs: list[tuple[float, float]] | None = None, tab_z: float = 0.0) -> None:
    lead_in, lead_out = lead
    start = lead_in.p0 if lead_in else path.start
    b.rapid(z=max(b.pos[2], ctx.clear_z))
    b.rapid(start[0], start[1])
    b.feed(z=z, f=ctx.plunge)
    if lead_in:
        b.arc(lead_in, z, f)
    if tabs and z < tab_z:
        cuts = sorted({c for iv in tabs for c in iv})
        segs = path.split_at(cuts)
        s = 0.0
        for seg in segs:
            mid = s + seg.length / 2
            in_tab = any(a < mid < bb for a, bb in tabs)
            zz = tab_z if in_tab else z
            if abs(b.pos[2] - zz) > 1e-9:
                b.feed(z=zz, f=ctx.plunge if zz < b.pos[2] else f)
            b.segment(seg, zz, f)
            s += seg.length
        if abs(b.pos[2] - z) > 1e-9:
            b.feed(z=z, f=ctx.plunge)
    else:
        for seg in path.segments:
            b.segment(seg, z, f)
    if lead_out:
        b.arc(lead_out, z, f)
    b.rapid(z=ctx.clear_z)


def _outside_profile(b: _Builder, outline: Profile, depth: float, ctx: CamContext) -> None:
    r = ctx.tool.radius
    part = outline.polygon
    tab_z = -ctx.thickness + ctx.tab_height if ctx.tabs else -1e9
    forbidden = part.buffer(r - 0.01)
    rough = offset_paths(part, r + ctx.allowance, outside=True)
    fin = offset_paths(part, r, outside=True)
    for p in rough:
        lead = lead_arcs(p, r, None, forbidden)
        tabs = _tab_intervals(p.length, ctx)
        for z in z_levels(depth, ctx.stepdown):
            _emit_contour(b, p, z, ctx.feed, ctx, lead, tabs, tab_z)
    for p in fin:
        lead = lead_arcs(p, r, None, forbidden)
        tabs = _tab_intervals(p.length, ctx)
        _emit_contour(b, p, -depth, ctx.finish_feed, ctx, lead, tabs, tab_z)
        if ctx.spring_pass:
            _emit_contour(b, p, -depth, ctx.finish_feed, ctx, lead, tabs, tab_z)


def _inside_profile(b: _Builder, prof: Profile, depth: float, ctx: CamContext) -> None:
    r = ctx.tool.radius
    hole = prof.polygon
    for off, f, levels in ((-(r + ctx.allowance), ctx.feed, z_levels(depth, ctx.stepdown)),
                           (-r, ctx.finish_feed, [-depth])):
        for p in offset_paths(hole, off, outside=False):
            allowed = hole.buffer(-r + 0.01)
            lead = lead_arcs(p, r, allowed, None)
            for z in levels:
                _emit_contour(b, p, z, f, ctx, lead)
            if f == ctx.finish_feed and ctx.spring_pass:
                _emit_contour(b, p, -depth, f, ctx, lead)


def _pocket(b: _Builder, prof: Profile, depth: float, ctx: CamContext) -> None:
    r = ctx.tool.radius
    stepover = 0.4 * ctx.tool.diameter
    base = prof.polygon.buffer(-(r + ctx.allowance), quad_segs=32)
    rings: list[Path2D] = []
    k = 0
    while True:
        g = base.buffer(-k * stepover, quad_segs=32) if k else base
        ps = _polys(g)
        if not ps:
            break
        for p in ps:
            rings.extend(offset_paths(p, 0, outside=False))
        k += 1
        if k > 500:
            break
    rings.reverse()  # od středu ven
    for z in z_levels(depth, ctx.stepdown):
        first = True
        for ring in rings:
            if first:
                b.rapid(z=max(b.pos[2], ctx.clear_z))
                b.rapid(ring.start[0], ring.start[1])
                b.feed(z=z, f=ctx.plunge)
                first = False
            else:
                b.feed(ring.start[0], ring.start[1], z, ctx.feed)
            for seg in ring.segments:
                b.segment(seg, z, ctx.feed)
        b.rapid(z=ctx.clear_z)
    _inside_finish_only(b, prof, depth, ctx)


def _inside_finish_only(b, prof: Profile, depth: float, ctx: CamContext) -> None:
    r = ctx.tool.radius
    for p in offset_paths(prof.polygon, -r, outside=False):
        lead = lead_arcs(p, r, prof.polygon.buffer(-r + 0.01), None)
        _emit_contour(b, p, -depth, ctx.finish_feed, ctx, lead)
        if ctx.spring_pass:
            _emit_contour(b, p, -depth, ctx.finish_feed, ctx, lead)


def _drill(b: _Builder, c: Circle, depth: float, ctx: CamContext) -> None:
    b.rapid(z=max(b.pos[2], ctx.clear_z))
    b.rapid(c.cx, c.cy)
    z = 0.0
    for zl in z_levels(depth, ctx.stepdown):
        b.feed(z=z + 0.3 if z < 0 else 0.3, f=ctx.rapid_feed)
        b.feed(z=zl, f=ctx.plunge)
        b.rapid(z=ctx.clear_z)
        z = zl
    b.rapid(z=ctx.clear_z)


def _helix_hole(b: _Builder, c: Circle, depth: float, ctx: CamContext) -> None:
    r = ctx.tool.radius
    Rr = c.r - r - ctx.allowance
    Rf = c.r - r
    if Rr < 0.05:
        Rr = Rf
    # hrubování šroubovicí (G3 = sousledně uvnitř díry)
    sx, sy = c.cx + Rr, c.cy
    b.rapid(z=max(b.pos[2], ctx.clear_z))
    b.rapid(sx, sy)
    b.feed(z=0.2, f=ctx.plunge)
    pitch = min(ctx.stepdown, 2 * math.pi * Rr * math.tan(math.radians(10)) if Rr > 0 else ctx.stepdown)
    pitch = max(0.2, pitch)
    z = 0.2
    full = Arc((sx, sy), (sx, sy), (c.cx, c.cy), False)
    while z > -depth + 1e-9:
        z = max(-depth, z - pitch)
        b.arc(full, z, ctx.feed)
    b.arc(full, -depth, ctx.feed)
    b.rapid(z=ctx.clear_z)
    # dokončení
    path = circle_path(c.cx, c.cy, Rf, cw=False)
    lead = lead_arcs(path, min(r, 0.45 * Rf), SPoint(c.cx, c.cy).buffer(Rf + 0.01, quad_segs=64), None)
    _emit_contour(b, path, -depth, ctx.finish_feed, ctx, lead)
    if ctx.spring_pass:
        _emit_contour(b, path, -depth, ctx.finish_feed, ctx, lead)


def _hole(b: _Builder, c: Circle, depth: float, through: bool, ctx: CamContext, warnings: list[str], fid: str) -> None:
    D = ctx.tool.diameter
    if c.d < D - 0.01:
        warnings.append(f"{fid}: díra Ø{c.d:.2f} je menší než fréza Ø{D:g} – vynechána.")
        return
    if c.d <= D * 1.1:
        _drill(b, c, depth, ctx)
    elif through or c.r - ctx.tool.radius <= ctx.tool.diameter * 0.9:
        _helix_hole(b, c, depth, ctx)
    else:
        prof = Profile(circle_path(c.cx, c.cy, c.r), c.polygon())
        _pocket(b, prof, depth, ctx)


def generate_toolpath(project, cfg: MachineConfig | None = None) -> Toolpath:
    ctx = make_context(project, cfg)
    m = ctx.cfg.machine
    start = (0.0, 0.0, m.safe_z)
    through = ctx.thickness + ctx.overcut
    geoms = project_geometry(project)
    ops: list[Operation] = []
    warnings: list[str] = []
    pos = start

    def run(name, fn):
        nonlocal pos
        b = _Builder(pos, m.rapid_feed, m.max_feed)
        fn(b)
        if b.moves:
            ops.append(Operation(name, b.moves))
        pos = b.pos

    # 1) díry a výřezy uvnitř, 2) kapsy, 3) vnější obrysy dílů (díl drží v polotovaru co nejdéle)
    for g in geoms:
        for c in g.holes:
            depth = through if (g.kind == "part" or g.hole_depth <= 0) else min(g.hole_depth, through)
            is_through = depth >= through - 1e-9
            run(f"{g.feature_id}: díra Ø{c.d:g}", lambda b, c=c, d=depth, t=is_through, fid=g.feature_id:
                _hole(b, c, d, t, ctx, warnings, fid))
    for g in geoms:
        for prof in g.cutouts:
            if g.cut_depth <= 0 or g.cut_depth >= through:
                run(f"{g.feature_id}: výřez", lambda b, p=prof: _inside_profile(b, p, through, ctx))
            else:
                run(f"{g.feature_id}: kapsa {g.cut_depth:g} mm", lambda b, p=prof, d=g.cut_depth: _pocket(b, p, d, ctx))
    for g in geoms:
        if g.outline is not None:
            run(f"{g.feature_id}: obrys", lambda b, o=g.outline: _outside_profile(b, o, through, ctx))

    # návrat do bezpečné výšky
    b = _Builder(pos, m.rapid_feed, m.max_feed)
    b.rapid(z=m.safe_z)
    if b.moves:
        ops.append(Operation("konec", b.moves))
    return Toolpath(ops, ctx.tool, start, warnings)


def toolpath_polylines(tp: Toolpath, step: float = 0.5) -> list[tuple[str, list[tuple[float, float, float]]]]:
    """Dráhy jako lomené čáry pro 3D náhled: [(druh, body)]."""
    out = []
    pos = tp.start
    for mv in tp.all_moves():
        if mv.kind == "arc":
            a = Arc((pos[0], pos[1]), (mv.x, mv.y), (mv.cx, mv.cy), mv.cw)
            n = max(2, int(a.length / step) + 1, int(abs(a.sweep) / 0.1) + 1)
            pts = []
            for i in range(n):
                s = a.length * i / (n - 1)
                px, py = a.point_at(s)
                pts.append((px, py, pos[2] + (mv.z - pos[2]) * i / (n - 1)))
            out.append(("cut", pts))
        else:
            out.append(("rapid" if mv.kind == "rapid" else "cut", [pos, (mv.x, mv.y, mv.z)]))
        pos = (mv.x, mv.y, mv.z)
    return out
