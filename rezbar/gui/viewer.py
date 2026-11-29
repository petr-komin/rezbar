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


def _polydata(shape) -> pv.PolyData:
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
                     assembly: bool = False, tool_diameter: float = 3.0) -> None:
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

    def _on_pick(self, actor, *args) -> None:
        fid = self._actor_ids.get(id(actor))
        if fid:
            self.featurePicked.emit(fid)

    # -------------------------------------------------------------- pohledy
    def view_top(self):
        self.plotter.view_xy()
        self.plotter.reset_camera()

    def view_front(self):
        self.plotter.view_xz()
        self.plotter.reset_camera()

    def view_iso(self):
        self.plotter.view_isometric()
        self.plotter.reset_camera()

    def close(self):
        self.plotter.close()
        return super().close()
