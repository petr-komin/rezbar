"""3D náhled v Qt okně (pyvista / VTK)."""
from __future__ import annotations

import json

import numpy as np
import pyvista as pv
from pyvistaqt import QtInteractor
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..geometry.solid import build_scene, tessellate

WOOD = "#d8b07a"
SELECTED = "#ff8c2a"
STOCK = "#bfae8f"
DIM = "#e8d36b"  # kóty (jako „Show Extents“ v LinuxCNC AXIS)
LIMITS = "#8fa3b8"  # pracovní rozsah stroje
AXIS_COLORS = ("#ff5050", "#50e050", "#5a8cff")


def _polydata(shape) -> pv.PolyData:
    if isinstance(shape, pv.DataSet):  # hotová síť (např. povrch reliéfu)
        return shape
    verts, tris = tessellate(shape, 0.05)
    if not tris:
        return pv.PolyData()
    faces = np.hstack([np.full((len(tris), 1), 3), np.asarray(tris)]).ravel()
    return pv.PolyData(np.asarray(verts, dtype=float), faces)


class Viewer3D(QWidget):
    featurePicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.plotter = QtInteractor(self)
        lay.addWidget(self.plotter.interactor)
        self.plotter.set_background("#2b2f36", top="#4a5361")
        self.plotter.enable_anti_aliasing("ssaa") if hasattr(self.plotter, "enable_anti_aliasing") else None
        self.plotter.add_axes()
        self._actors: dict[str, object] = {}
        self._actor_ids: dict[int, str] = {}
        self._cache_key = None
        self._meshes: dict[str, pv.PolyData] = {}
        self._stock_mesh = None
        self._first = True
        try:
            self.plotter.enable_mesh_picking(self._on_pick, use_actor=True, show=False, left_clicking=True,
                                             show_message=False)
        except TypeError:
            pass

    # -------------------------------------------------------------- scéna
    def update_scene(self, project, selected: str | None = None, toolpath_lines=None,
                     assembly: bool = False, tool_diameter: float = 3.0, machine=None,
                     show_machine: bool = True, show_dims: bool = True, zero=(0.0, 0.0, 0.0)) -> None:
        key = (json.dumps(project.to_dict(), sort_keys=True), assembly, tool_diameter)
        if key != self._cache_key:
            sc = build_scene(project, assembly=assembly, tool_diameter=tool_diameter)
            self._meshes = {fid: _polydata(s) for fid, s in sc.parts.items()}
            self._stock_mesh = _polydata(sc.stock) if sc.stock is not None else None
            self._cache_key = key
        cam = self.plotter.camera_position
        self.plotter.clear_actors() if hasattr(self.plotter, "clear_actors") else self.plotter.clear()
        self._actors.clear()
        self._actor_ids.clear()
        for fid, mesh in self._meshes.items():
            if mesh.n_points == 0:
                continue
            a = self.plotter.add_mesh(mesh, color=SELECTED if fid == selected else WOOD, smooth_shading=False,
                                      specular=0.2, pickable=True, name=f"part_{fid}")
            self._actors[fid] = a
            self._actor_ids[id(a)] = fid
        if self._stock_mesh is not None and self._stock_mesh.n_points:
            self.plotter.add_mesh(self._stock_mesh, color=STOCK, opacity=0.35, pickable=False, name="stock")
        elif not assembly:
            s = project.stock
            self.plotter.add_mesh(pv.Box((0, s.width, 0, s.height, -s.thickness, 0)), style="wireframe",
                                  color="#888888", pickable=False, name="stock")
        if toolpath_lines:
            self._add_toolpaths(toolpath_lines)
        focus = self._content_bounds(project, toolpath_lines, assembly)
        self._focus = focus
        size = max(focus[1] - focus[0], focus[3] - focus[2], 20.0)
        zero = tuple(zero) if not assembly else (0.0, 0.0, 0.0)
        self._add_origin(size, zero)
        if machine is not None and show_machine and not assembly:
            self._add_machine(machine, size, zero)
        if show_dims and not assembly:
            if toolpath_lines:
                b = self._lines_bounds(toolpath_lines)
                self._add_extents(b, size, "dráhy", zero)
            else:
                self._add_extents(focus, size, "díly", zero)
        if self._first:
            self.view_iso()
            self._first = False
        else:
            self.plotter.camera_position = cam
        self.plotter.render()

    def _add_toolpaths(self, lines) -> None:
        for kind, color in (("cut", "#ff3b3b"), ("rapid", "#55c8ff")):
            pts, cells = [], []
            for k, seg in lines:
                if k != kind or len(seg) < 2:
                    continue
                start = len(pts)
                pts.extend(seg)
                cells.append([len(seg)] + list(range(start, start + len(seg))))
            if not pts:
                continue
            poly = pv.PolyData(np.asarray(pts, dtype=float))
            poly.lines = np.hstack(cells)
            self.plotter.add_mesh(poly, color=color, line_width=1.5 if kind == "cut" else 1.0,
                                  pickable=False, name=f"tp_{kind}", opacity=1.0 if kind == "cut" else 0.6)

    def show_job(self, shapes, toolpath_lines=None, show_dims: bool = True, reset_view: bool = False,
                 zero=(0.0, 0.0, 0.0)) -> None:
        """Samostatný program (prstový spoj, válec, díra): obrobek, dráhy, nula G54 a kóty.

        `shapes` = [(cq.Shape, barva, průhlednost)].
        """
        cam = self.plotter.camera_position
        self.plotter.clear_actors() if hasattr(self.plotter, "clear_actors") else self.plotter.clear()
        self._actors.clear()
        self._actor_ids.clear()
        self._meshes = {}
        self._cache_key = None
        bs = []
        for i, (shape, color, opacity) in enumerate(shapes):
            mesh = _polydata(shape)
            if mesh.n_points:
                self.plotter.add_mesh(mesh, color=color, opacity=opacity, pickable=False, name=f"job_{i}",
                                      specular=0.2, smooth_shading=isinstance(shape, pv.DataSet))
                bs.append(mesh.bounds)
        if toolpath_lines:
            self._add_toolpaths(toolpath_lines)
            bs.append(self._lines_bounds(toolpath_lines))
        b = np.asarray(bs, dtype=float) if bs else np.asarray([(0, 50, 0, 50, -10, 0)], dtype=float)
        focus = (b[:, 0].min(), b[:, 1].max(), b[:, 2].min(), b[:, 3].max(), b[:, 4].min(), b[:, 5].max())
        self._focus = focus
        size = max(focus[1] - focus[0], focus[3] - focus[2], 20.0)
        self._add_origin(size, zero)
        if show_dims and toolpath_lines:
            self._add_extents(self._lines_bounds(toolpath_lines), size, "dráhy", zero)
        if self._first or reset_view:
            self.view_iso()
            self._first = False
        else:
            self.plotter.camera_position = cam
        self.plotter.render()

    def set_side_light(self, on: bool, azimuth: float = 135.0, elevation: float = 20.0) -> None:
        """Nízké boční světlo – zvýrazní plastičnost reliéfu (jako šikmé světlo na dřevě)."""
        self.plotter.remove_all_lights()
        if not on:
            self.plotter.enable_lightkit()
            self.plotter.render()
            return
        f = self._focus if getattr(self, "_focus", None) else (0, 100, 0, 100, -10, 0)
        c = np.array([(f[0] + f[1]) / 2, (f[2] + f[3]) / 2, f[5]])
        size = max(f[1] - f[0], f[3] - f[2], 50.0)
        a, e = np.radians(azimuth), np.radians(elevation)
        pos = c + size * 3 * np.array([np.cos(a) * np.cos(e), np.sin(a) * np.cos(e), np.sin(e)])
        self.plotter.add_light(pv.Light(position=tuple(pos), focal_point=tuple(c), light_type="scene light",
                                        intensity=1.0))
        self.plotter.add_light(pv.Light(light_type="headlight", intensity=0.25))
        self.plotter.render()

    # -------------------------------------------------------------- nula, stroj, kóty
    @staticmethod
    def _lines_bounds(lines):
        """X/Y a spodní Z z řezů, horní Z ze všech pohybů (přejezdová výška)."""
        allp = np.asarray([p for _k, seg in lines for p in seg], dtype=float)
        cut = [p for k, seg in lines if k == "cut" for p in seg]
        pts = np.asarray(cut, dtype=float) if cut else allp
        return (pts[:, 0].min(), pts[:, 0].max(), pts[:, 1].min(), pts[:, 1].max(), pts[:, 2].min(), allp[:, 2].max())

    def _content_bounds(self, project, toolpath_lines, assembly):
        """Obálka obrobku (polotovar, díly, dráhy) – na ni míří pohledy, ne na celý stroj."""
        bs = [m.bounds for m in self._meshes.values() if m.n_points]
        if not assembly:
            s = project.stock
            bs.append((0, s.width, 0, s.height, -s.thickness, 0))
        if toolpath_lines:
            bs.append(self._lines_bounds(toolpath_lines))
        if not bs:
            return (0, 100, 0, 100, -10, 0)
        b = np.asarray(bs, dtype=float)
        return (b[:, 0].min(), b[:, 1].max(), b[:, 2].min(), b[:, 3].max(), b[:, 4].min(), b[:, 5].max())

    def _line(self, pts, color, width=1.5, name=None, opacity=1.0):
        self.plotter.add_mesh(pv.lines_from_points(np.asarray(pts, dtype=float)), color=color, line_width=width,
                              pickable=False, name=name, opacity=opacity)

    def _label(self, pos, text, color, name, size=11, right=False):
        self.plotter.add_point_labels([pos], [text], font_size=size, text_color=color, shape=None,
                                      show_points=False, always_visible=True, bold=False, pickable=False,
                                      name=name, reset_camera=False,
                                      justification_horizontal="right" if right else None)

    def _add_origin(self, size, at=(0.0, 0.0, 0.0)):
        """Nula obrobku G54: osový kříž X (červená), Y (zelená), Z (modrá) jako v AXIS."""
        L = max(10.0, round(size * 0.08))
        for i, (axis, c) in enumerate(zip("XYZ", AXIS_COLORS)):
            end = list(at)
            end[i] += L
            self._line([at, end], c, 3, name=f"origin_{axis}")
            self._label(end, axis, c, f"origin_lbl_{axis}", 13)
        self.plotter.add_mesh(pv.Sphere(radius=L * 0.06, center=at), color="white", pickable=False,
                              name="origin_pt")
        self._label(at, "  G54 X0 Y0 Z0", "white", "origin_lbl", 11)

    def _add_machine(self, m, size, at=(0.0, 0.0, 0.0)):
        """Pracovní rozsah stroje a nula stroje (G53) v souřadnicích obrobku."""
        if m.work_offset is None:
            self._add_machine_unplaced(m)
            return
        off = {k: v - at["XYZ".index(k)] for k, v in m.work_offset.items() if k in "XYZ"}
        lo, hi = [], []
        for name in "XYZ":
            try:
                a = m.axis(name)
            except KeyError:
                return
            lo.append(a.min - off.get(name, 0.0))
            hi.append(a.max - off.get(name, 0.0))
        self.plotter.add_mesh(pv.Box((lo[0], hi[0], lo[1], hi[1], lo[2], hi[2])), style="wireframe", color=LIMITS,
                              line_width=1, opacity=0.7, pickable=False, name="machine_limits")
        z0 = tuple(-off.get(n, 0.0) for n in "XYZ")
        k = max(4.0, size * 0.025)
        for i in range(3):
            a, b = list(z0), list(z0)
            a[i] -= k
            b[i] += k
            self._line([a, b], LIMITS, 2, name=f"mzero_{i}")
        self._label(z0, "stroj 0 (G53)  ", LIMITS, "mzero_lbl", 10, right=True)
        self._label((hi[0], hi[1], hi[2]), f"rozsah stroje {hi[0] - lo[0]:g}×{hi[1] - lo[1]:g}×{hi[2] - lo[2]:g}",
                    LIMITS, "limits_lbl", 10)

    def _add_machine_unplaced(self, m):
        """Poloha G54 na stroji není známá: rozsah stroje přiložený k levému přednímu rohu obrobku."""
        b = getattr(self, "_focus", None)
        if b is None:
            return
        try:
            lx, ly, lz = (m.axis(n).max - m.axis(n).min for n in "XYZ")
        except KeyError:
            return
        self.plotter.add_mesh(pv.Box((b[0], b[0] + lx, b[2], b[2] + ly, b[4], b[4] + lz)), style="wireframe",
                              color=LIMITS, line_width=1, opacity=0.5, pickable=False, name="machine_limits")
        self._label((b[0] + lx, b[2] + ly, b[4] + lz), f"rozsah stroje {lx:g}×{ly:g}×{lz:g} "
                    "(poloha podle upnutí)", LIMITS, "limits_lbl", 10)

    def _add_extents(self, b, size, what, at=(0.0, 0.0, 0.0)):
        """Kóty obálky – min a max u konců (v souřadnicích G54), délka uprostřed (jako „Show Extents“ v AXIS)."""
        x0, x1, y0, y1, z0, z1 = b
        ox, oy, oz = at
        g = size * 0.07  # odsazení kótovací čáry
        t = size * 0.015  # značky na koncích
        # X: pod obrobkem (před přední hranou), v rovině Z0
        yd = y0 - g
        self._line([(x0, yd, z1), (x1, yd, z1)], DIM, 1.5, "dim_x")
        self._line([(x0, y0, z1), (x0, yd - t, z1)], DIM, 1, "dim_x_e0", 0.6)
        self._line([(x1, y0, z1), (x1, yd - t, z1)], DIM, 1, "dim_x_e1", 0.6)
        self._label((x0, yd - 2 * t, z1), f"{x0 - ox:.2f}", DIM, "dim_x_min", 10)
        self._label((x1, yd - 2 * t, z1), f"{x1 - ox:.2f}", DIM, "dim_x_max", 10)
        self._label(((x0 + x1) / 2, yd, z1), f"X {x1 - x0:.2f} mm", DIM, "dim_x_len", 12)
        # Y: vlevo od obrobku
        xd = x0 - g
        self._line([(xd, y0, z1), (xd, y1, z1)], DIM, 1.5, "dim_y")
        self._line([(x0, y0, z1), (xd - t, y0, z1)], DIM, 1, "dim_y_e0", 0.6)
        self._line([(x0, y1, z1), (xd - t, y1, z1)], DIM, 1, "dim_y_e1", 0.6)
        self._label((xd - 2 * t, y0, z1), f"{y0 - oy:.2f}", DIM, "dim_y_min", 10)
        self._label((xd - 2 * t, y1, z1), f"{y1 - oy:.2f}", DIM, "dim_y_max", 10)
        self._label((xd, (y0 + y1) / 2, z1), f"Y {y1 - y0:.2f} mm", DIM, "dim_y_len", 12)
        # Z: v pravém předním rohu (levý přední roh patří nule G54)
        xz, yz = x1 + g, y0 - g
        self._line([(xz, yz, z0), (xz, yz, z1)], DIM, 1.5, "dim_z")
        self._line([(x1, y0, z0), (xz + t, yz - t, z0)], DIM, 1, "dim_z_e0", 0.6)
        self._line([(x1, y0, z1), (xz + t, yz - t, z1)], DIM, 1, "dim_z_e1", 0.6)
        self._label((xz + t, yz - t, z0), f"{z0 - oz:.2f}", DIM, "dim_z_min", 10)
        self._label((xz + t, yz - t, z1), f"{z1 - oz:.2f}", DIM, "dim_z_max", 10)
        self._label((xz + 2 * t, yz, (z0 + z1) / 2), f"Z {z1 - z0:.2f} mm", DIM, "dim_z_len", 12)
        self._label((x1, y1, z1), f"obálka: {what}", DIM, "dim_what", 9)

    def _on_pick(self, actor, *args) -> None:
        fid = self._actor_ids.get(id(actor))
        if fid:
            self.featurePicked.emit(fid)

    # -------------------------------------------------------------- pohledy
    def _reset(self):
        """Zaměřit na obrobek (s kótami), ne na celý rozsah stroje."""
        b = getattr(self, "_focus", None)
        if b is None:
            self.plotter.reset_camera()
            return
        m = max(b[1] - b[0], b[3] - b[2], 20.0) * 0.15
        self.plotter.reset_camera(bounds=(b[0] - m, b[1] + m, b[2] - m, b[3] + m, b[4], b[5]))

    def view_top(self):
        self.plotter.view_xy()
        self._reset()

    def view_front(self):
        self.plotter.view_xz()
        self._reset()

    def view_iso(self):
        # zepředu zprava shora jako v AXIS: nula G54 (levý přední roh) je blíž k divákovi
        self.plotter.view_vector((0.8, -1.4, 1.1), viewup=(0, 0, 1))
        self._reset()

    def close(self):
        self.plotter.close()
        return super().close()
