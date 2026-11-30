"""Stavba 3D těles v CadQuery a export STEP / STL / DXF."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cadquery as cq
from shapely.geometry import Polygon
from shapely.ops import unary_union

from .geom2d import Arc, Path2D, fit_segments
from .shapes import FeatureGeometry, project_geometry, stock_polygon


def _v(p, z=0.0) -> cq.Vector:
    return cq.Vector(p[0], p[1], z)


def path_wire(path: Path2D, z: float = 0.0) -> cq.Wire:
    edges = []
    for s in path.segments:
        if isinstance(s, Arc):
            edges.append(cq.Edge.makeThreePointArc(_v(s.p0, z), _v(s.midpoint(), z), _v(s.p1, z)))
        else:
            edges.append(cq.Edge.makeLine(_v(s.p0, z), _v(s.p1, z)))
    return cq.Wire.assembleEdges(edges)


def _ring_path(coords) -> Path2D:
    return fit_segments(list(coords)[:-1], closed=True, tol=0.005)


def polygon_solid(poly: Polygon, z0: float, height: float) -> cq.Solid | None:
    if poly.is_empty or poly.area < 1e-6:
        return None
    outer = path_wire(_ring_path(poly.exterior.coords), z0)
    inner = [path_wire(_ring_path(r.coords), z0) for r in poly.interiors]
    face = cq.Face.makeFromWires(outer, inner)
    return cq.Solid.extrudeLinear(face, cq.Vector(0, 0, height))


def path_solid(outer: Path2D, holes: list[Path2D], z0: float, height: float) -> cq.Solid:
    face = cq.Face.makeFromWires(path_wire(outer, z0), [path_wire(h, z0) for h in holes])
    return cq.Solid.extrudeLinear(face, cq.Vector(0, 0, height))


@dataclass
class SceneSolids:
    parts: dict[str, cq.Shape]  # id prvku -> těleso dílu
    stock: cq.Shape | None  # zbytek polotovaru po vyřezání


def _cutter_solids(g: FeatureGeometry, thickness: float) -> list[cq.Solid]:
    """Tělesa odebíraná samostatnými dírami a kapsami (od horní plochy Z0 dolů)."""
    from .geom2d import circle_path

    out = []
    depth_h = g.hole_depth if g.hole_depth > 0 else thickness + 1
    for c in g.holes:
        out.append(path_solid(circle_path(c.cx, c.cy, c.r), [], -depth_h, depth_h + 1))
    depth_c = g.cut_depth if g.cut_depth > 0 else thickness + 1
    for p in g.cutouts:
        out.append(path_solid(p.path, [], -depth_c, depth_c + 1))
    return out


def _bbox_overlap(a: cq.Shape, b: cq.Shape) -> bool:
    A, B = a.BoundingBox(), b.BoundingBox()
    return A.xmin <= B.xmax and B.xmin <= A.xmax and A.ymin <= B.ymax and B.ymin <= A.ymax


def build_scene(project, assembly: bool = False, tool_diameter: float = 3.0, with_stock: bool = True) -> SceneSolids:
    from .geom2d import circle_path

    T = project.stock.thickness
    geoms = project_geometry(project, assembly, tool_diameter / 2)
    cutters = []
    for g in geoms:
        if g.kind != "part":
            cutters.extend(_cutter_solids(g, T))
    parts: dict[str, cq.Shape] = {}
    for g in geoms:
        if g.outline is None:
            continue
        holes = [circle_path(c.cx, c.cy, c.r) for c in g.holes]
        t = min(g.thickness, T) if g.thickness > 0 else T
        solid: cq.Shape = path_solid(g.outline.path, holes, -T, t)
        for c in cutters:
            if _bbox_overlap(solid, c):
                solid = solid.cut(c)
        parts[g.feature_id] = solid
    stock = None
    if with_stock and not assembly:
        rem = stock_polygon(project)
        kerf = [g.outline.polygon.buffer(tool_diameter, quad_segs=16) for g in geoms if g.outline is not None]
        if kerf:
            rem = rem.difference(unary_union(kerf))
        polys = [rem] if isinstance(rem, Polygon) else list(getattr(rem, "geoms", []))
        solids = [s for p in polys if (s := polygon_solid(p, -T, T)) is not None]
        if solids:
            stock = cq.Compound.makeCompound(solids)
            for c in cutters:
                stock = stock.cut(c)
    return SceneSolids(parts, stock)


def tessellate(shape: cq.Shape, tol: float = 0.05):
    """Vrátí (vrcholy Nx3, trojúhelníky Mx3) pro náhled."""
    verts, tris = shape.tessellate(tol, 0.2)
    return [(v.x, v.y, v.z) for v in verts], tris


# ------------------------------------------------------------------ exporty
def export_step(project, path: str | Path) -> None:
    sc = build_scene(project, with_stock=False)
    cq.exporters.export(cq.Compound.makeCompound(list(sc.parts.values())), str(path), "STEP")


def export_stl(project, path: str | Path) -> None:
    sc = build_scene(project, with_stock=False)
    cq.exporters.export(cq.Compound.makeCompound(list(sc.parts.values())), str(path), "STL",
                        tolerance=0.02, angularTolerance=0.1)


def export_dxf(project, path: str | Path) -> None:
    """2D výkres obrysů s přesnými oblouky (vrstvy OBRYS, DIRY, KAPSY)."""
    import ezdxf

    doc = ezdxf.new("R2010", setup=True)
    doc.units = ezdxf.units.MM
    for name, color in (("OBRYS", 7), ("DIRY", 1), ("KAPSY", 3), ("POLOTOVAR", 8)):
        doc.layers.add(name, color=color)
    msp = doc.modelspace()

    def add_path(p: Path2D, layer: str):
        import math
        for s in p.segments:
            if isinstance(s, Arc):
                a0 = math.degrees(s.a0)
                a1 = math.degrees(s.a0 + s.sweep)
                if s.cw:
                    a0, a1 = a1, a0
                msp.add_arc((s.c[0], s.c[1]), s.radius, a0, a1, dxfattribs={"layer": layer})
            else:
                msp.add_line(s.p0, s.p1, dxfattribs={"layer": layer})

    s = project.stock
    msp.add_lwpolyline([(0, 0), (s.width, 0), (s.width, s.height), (0, s.height)], close=True,
                       dxfattribs={"layer": "POLOTOVAR"})
    for g in project_geometry(project):
        if g.outline is not None:
            add_path(g.outline.path, "OBRYS")
        for c in g.holes:
            msp.add_circle((c.cx, c.cy), c.r, dxfattribs={"layer": "DIRY"})
        for p in g.cutouts:
            add_path(p.path, "KAPSY")
    doc.saveas(str(path))
