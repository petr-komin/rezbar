"""Hlavní okno aplikace."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QDockWidget, QFileDialog,
                               QFormLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                               QToolBar, QTreeWidget, QTreeWidgetItem)
from shapely.geometry import Point as SPoint
from shapely.ops import unary_union

from ..cam.gcode import project_zero, generate_gcode
from ..cam.machine import load_config
from ..cam.toolpath import toolpath_polylines
from ..geometry.gear import GearDims
from ..geometry.shapes import project_geometry
from ..model.commands import AddFeature, CommandStack, CreateGearPair, DeleteFeature
from ..model.features import FEATURE_TYPES
from ..model.project import Project
from ..validate.validator import has_errors, validate
from .chat import ChatPanel, MainThreadRunner
from .spinbox import DoubleSpinBox, SpinBox
from .inspector import Inspector
from .viewer import Viewer3D


def free_spot(project: Project, radius: float, margin: float = 8.0) -> tuple[float, float]:
    """Najde volné místo na polotovaru pro nový díl daného poloměru."""
    taken = [g.footprint().buffer(margin) for g in project_geometry(project) if not g.footprint().is_empty]
    occ = unary_union(taken) if taken else None
    s = project.stock
    step = max(5.0, radius / 2)
    y = radius + margin
    while y <= s.height - radius - margin + 1e-9:
        x = radius + margin
        while x <= s.width - radius - margin + 1e-9:
            c = SPoint(x, y).buffer(radius)
            if occ is None or not c.intersects(occ):
                return x, y
            x += step
        y += step
    return s.width / 2, s.height / 2


class GearPairDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Soukolí")
        f = QFormLayout(self)
        self.m = DoubleSpinBox(); self.m.setRange(0.5, 20); self.m.setValue(4); self.m.setSuffix(" mm")
        self.z1 = SpinBox(); self.z1.setRange(6, 300); self.z1.setValue(20)
        self.z2 = SpinBox(); self.z2.setRange(6, 300); self.z2.setValue(40)
        self.t = DoubleSpinBox(); self.t.setRange(1, 100); self.t.setValue(12); self.t.setSuffix(" mm")
        self.b1 = DoubleSpinBox(); self.b1.setRange(0, 100); self.b1.setValue(8); self.b1.setSuffix(" mm")
        self.b2 = DoubleSpinBox(); self.b2.setRange(0, 100); self.b2.setValue(8); self.b2.setSuffix(" mm")
        self.info = QLabel()
        for lbl, w in (("Modul (společný)", self.m), ("Zuby kola 1", self.z1), ("Zuby kola 2", self.z2),
                       ("Tloušťka", self.t), ("Díra kola 1", self.b1), ("Díra kola 2", self.b2)):
            f.addRow(lbl, w)
            if hasattr(w, "valueChanged"):
                w.valueChanged.connect(self._upd)
        f.addRow(self.info)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self._upd()

    def _upd(self):
        m, z1, z2 = self.m.value(), self.z1.value(), self.z2.value()
        gap = min(GearDims(m, z1).root_gap_chord(), GearDims(m, z2).root_gap_chord())
        self.info.setText(f"Osová vzdálenost: <b>{m * (z1 + z2) / 2:g} mm</b><br>"
                          f"Převodový poměr: <b>{z2}:{z1} = {z2 / z1:.3f}</b><br>"
                          f"Nejužší mezera u paty: {gap:.2f} mm")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.stack = CommandStack(Project())
        self.selected: str | None = None
        self.path: Path | None = None
        self.show_toolpaths = False
        self.assembly = False
        self._toolpath_lines = None
        self._toolpath_key = None
        self.resize(1500, 920)

        self.viewer = Viewer3D(self)
        self.setCentralWidget(self.viewer)
        self.viewer.featurePicked.connect(self.select)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Prvek", "Typ"])
        self.tree.itemSelectionChanged.connect(self._tree_selected)
        self._dock(self.tree, "Prvky", Qt.LeftDockWidgetArea)

        self.inspector = Inspector(self.cfg)
        self.inspector.commandRequested.connect(self.execute)
        self._dock(self.inspector, "Inspektor", Qt.RightDockWidgetArea)

        self.runner = MainThreadRunner()
        self.chat = ChatPanel(self._make_session, self._selection_context)
        self._dock(self.chat, "Chat s AI", Qt.RightDockWidgetArea)

        self.issues = QListWidget()
        self.issues.itemClicked.connect(lambda it: it.data(Qt.UserRole) and self.select(it.data(Qt.UserRole)))
        self._dock(self.issues, "Kontrola vyrobitelnosti", Qt.BottomDockWidgetArea)

        self._build_toolbar()
        self.stack.listeners.append(self._on_model_changed)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_view)
        self._on_model_changed()

    # -------------------------------------------------------------- UI stavba
    def _dock(self, w, title, area):
        d = QDockWidget(title, self)
        d.setObjectName(title)
        d.setWidget(w)
        self.addDockWidget(area, d)
        return d

    def _act(self, tb, text, slot, shortcut=None, checkable=False, tip=None):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        if tip:
            a.setToolTip(tip)
        tb.addAction(a)
        return a

    def _build_toolbar(self):
        tb = QToolBar("Hlavní")
        tb.setObjectName("main")
        self.addToolBar(tb)
        self._act(tb, "Nový", self.new_project, QKeySequence.New)
        self._act(tb, "Otevřít", self.open_project, QKeySequence.Open)
        self._act(tb, "Uložit", self.save_project, QKeySequence.Save)
        tb.addSeparator()
        self.a_undo = self._act(tb, "Zpět", lambda: self.stack.undo(), QKeySequence.Undo)
        self.a_redo = self._act(tb, "Znovu", lambda: self.stack.redo(), QKeySequence.Redo)
        tb.addSeparator()
        self._act(tb, "+ Kolo", lambda: self.add("gear"))
        self._act(tb, "+ Soukolí", self.add_gear_pair)
        self._act(tb, "+ Díra", lambda: self.add("hole"))
        self._act(tb, "+ Kapsa", lambda: self.add("pocket"))
        self._act(tb, "+ Deska", lambda: self.add("plate"))
        self._act(tb, "Smazat", self.delete_selected, QKeySequence.Delete)
        tb.addSeparator()
        self._act(tb, "Shora", self.viewer.view_top)
        self._act(tb, "Zepředu", self.viewer.view_front)
        self._act(tb, "Izometrie", self.viewer.view_iso)
        self.a_asm = self._act(tb, "Sestava", self._toggle_assembly, checkable=True,
                               tip="Zobrazit soukolí v záběru (jinak rozložení pro frézování)")
        self.a_tp = self._act(tb, "Dráhy", self._toggle_toolpaths, checkable=True, tip="Zobrazit dráhy nástroje")
        self.a_machine = self._act(tb, "Stroj", lambda _on: self._refresh_view(), checkable=True,
                                   tip="Pracovní rozsah stroje a nula stroje (G53)")
        self.a_dims = self._act(tb, "Kóty", lambda _on: self._refresh_view(), checkable=True,
                                tip="Rozměry obálky dílů / drah (min, max, délka)")
        self.a_machine.setChecked(True)
        self.a_dims.setChecked(True)
        tb.addSeparator()
        self._act(tb, "STEP", lambda: self.export("step"))
        self._act(tb, "STL", lambda: self.export("stl"))
        self._act(tb, "DXF", lambda: self.export("dxf"))
        self._act(tb, "Generovat G-code", self.generate_gcode, "Ctrl+G")
        tb.addSeparator()
        self._act(tb, "Spoje a kruhy", self.open_joints,
                  tip="Samostatné programy: prstový spoj (zubok), válec, díra – s vlastní nulou na obrobku")
        self._act(tb, "Reliéf z fotky", self.open_relief,
                  tip="Fotka → AI mapa hloubky → reliéf, hrubování válcovou a dokončení kulovou frézou")

    def open_joints(self):
        from .joints_dialog import JointsDialog

        dlg = getattr(self, "_joints", None)
        try:
            if dlg is not None and dlg.isVisible():
                dlg.raise_()
                dlg.activateWindow()
                return
        except RuntimeError:  # okno už Qt smazal
            pass
        self._joints = JointsDialog(self.cfg, self)
        self._joints.setAttribute(Qt.WA_DeleteOnClose)
        self._joints.show()

    def open_relief(self):
        from .relief_dialog import ReliefDialog

        dlg = getattr(self, "_relief", None)
        try:
            if dlg is not None and dlg.isVisible():
                dlg.raise_()
                dlg.activateWindow()
                return
        except RuntimeError:
            pass
        self._relief = ReliefDialog(self.cfg, self)
        self._relief.setAttribute(Qt.WA_DeleteOnClose)
        self._relief.show()

    # -------------------------------------------------------------- model ↔ GUI
    def execute(self, cmd):
        try:
            return self.stack.execute(cmd)
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage(f"Nelze provést: {e}", 8000)
            QApplication.beep()
            self.inspector.refresh(self.stack.project, self.selected)
            return None

    def _on_model_changed(self):
        p = self.stack.project
        if self.selected and not p.find(self.selected):
            self.selected = None
        self.a_undo.setEnabled(self.stack.can_undo)
        self.a_redo.setEnabled(self.stack.can_redo)
        name = self.path.name if self.path else "bez názvu"
        self.setWindowTitle(f"rezbar – {name}{' *' if self.stack.dirty else ''}")
        self._rebuild_tree()
        self.inspector.refresh(p, self.selected)
        self._refresh_issues()
        self._refresh_timer.start(30)

    def _rebuild_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        p = self.stack.project
        root = QTreeWidgetItem([f"Polotovar {p.stock.width:g}×{p.stock.height:g}×{p.stock.thickness:g}", ""])
        root.setData(0, Qt.UserRole, None)
        self.tree.addTopLevelItem(root)
        for f in p.features:
            it = QTreeWidgetItem([f.name or f.id, FEATURE_TYPES[f.type].label])
            it.setData(0, Qt.UserRole, f.id)
            root.addChild(it)
            if f.id == self.selected:
                it.setSelected(True)
        root.setExpanded(True)
        if self.selected is None:
            root.setSelected(True)
        self.tree.blockSignals(False)

    def _refresh_issues(self):
        self.issues.clear()
        issues = validate(self.stack.project, self.cfg)
        if not issues:
            self.issues.addItem("✔ Bez problémů.")
        for i in issues:
            it = QListWidgetItem(str(i))
            it.setData(Qt.UserRole, i.feature_id)
            it.setForeground({"error": Qt.red, "warning": Qt.darkYellow, "info": Qt.gray}[i.level])
            self.issues.addItem(it)

    def _refresh_view(self):
        tp_lines = None
        if self.show_toolpaths and not self.assembly:
            import json
            key = json.dumps(self.stack.project.to_dict(), sort_keys=True)
            if key != self._toolpath_key:
                try:
                    _, tp, _ = generate_gcode(self.stack.project, self.cfg)
                    self._toolpath_lines = toolpath_polylines(tp)
                except Exception as e:  # noqa: BLE001
                    self._toolpath_lines = None
                    self.statusBar().showMessage(f"Dráhy nelze spočítat: {e}", 8000)
                self._toolpath_key = key
            tp_lines = self._toolpath_lines
        try:
            tool_d = self.cfg.tool(self.stack.project.cam.tool).diameter
        except KeyError:
            tool_d = 3.0
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.viewer.update_scene(self.stack.project, self.selected, tp_lines, self.assembly, tool_d,
                                     machine=self.cfg.machine, show_machine=self.a_machine.isChecked(),
                                     show_dims=self.a_dims.isChecked(),
                                     zero=project_zero(self.stack.project, self.cfg))
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage(f"Náhled selhal: {e}", 8000)
        finally:
            QApplication.restoreOverrideCursor()

    def select(self, fid: str | None):
        if fid is not None and not self.stack.project.find(fid):
            fid = None
        self.selected = fid
        self._rebuild_tree()
        self.inspector.refresh(self.stack.project, fid)
        self._refresh_timer.start(30)

    def _tree_selected(self):
        items = self.tree.selectedItems()
        self.select(items[0].data(0, Qt.UserRole) if items else None)

    def _toggle_assembly(self, on):
        self.assembly = on
        self._refresh_view()

    def _toggle_toolpaths(self, on):
        self.show_toolpaths = on
        self._refresh_view()

    # -------------------------------------------------------------- akce
    def add(self, ftype: str):
        params = {}
        p = self.stack.project
        if ftype in ("gear", "plate"):
            params["thickness"] = p.stock.thickness
        radius = {"gear": 4 * 22 / 2, "plate": 42, "hole": 6, "pocket": 22}[ftype]
        x, y = free_spot(p, radius)
        fid = self.execute(AddFeature(ftype, params, x, y))
        if fid:
            self.select(fid)

    def add_gear_pair(self):
        d = GearPairDialog(self)
        d.t.setValue(self.stack.project.stock.thickness)
        if d.exec() != QDialog.Accepted:
            return
        r1 = d.m.value() * (d.z1.value() + 2) / 2
        x, y = free_spot(self.stack.project, r1)
        ids = self.execute(CreateGearPair(d.m.value(), d.z1.value(), d.z2.value(), d.t.value(),
                                          d.b1.value(), d.b2.value(), x, y))
        if ids:
            self.select(ids[1])

    def delete_selected(self):
        if self.selected:
            self.execute(DeleteFeature(self.selected))

    def _confirm_discard(self) -> bool:
        if not self.stack.dirty:
            return True
        r = QMessageBox.question(self, "Neuložené změny", "Projekt má neuložené změny. Zahodit je?")
        return r == QMessageBox.Yes

    def new_project(self):
        if self._confirm_discard():
            self.path = None
            self.selected = None
            self.stack.reset(Project())

    def open_project(self):
        if not self._confirm_discard():
            return
        fn, _ = QFileDialog.getOpenFileName(self, "Otevřít projekt", "", "Projekt rezbar (*.json)")
        if fn:
            try:
                p = Project.load(fn)
            except Exception as e:  # noqa: BLE001
                QMessageBox.critical(self, "Chyba", f"Projekt nelze načíst:\n{e}")
                return
            self.path = Path(fn)
            self.selected = None
            self.stack.reset(p)

    def save_project(self):
        if self.path is None:
            fn, _ = QFileDialog.getSaveFileName(self, "Uložit projekt", "projekt.json", "Projekt rezbar (*.json)")
            if not fn:
                return
            self.path = Path(fn if fn.endswith(".json") else fn + ".json")
        self.stack.project.name = self.path.stem
        self.stack.project.save(self.path)
        self.stack.dirty = False
        self._on_model_changed()
        self.statusBar().showMessage(f"Uloženo do {self.path}", 5000)

    def export(self, kind: str):
        from ..geometry import solid
        base = (self.path.stem if self.path else "dil") + f".{kind}"
        fn, _ = QFileDialog.getSaveFileName(self, f"Export {kind.upper()}", base, f"{kind.upper()} (*.{kind})")
        if not fn:
            return
        try:
            getattr(solid, f"export_{kind}")(self.stack.project, fn)
            self.statusBar().showMessage(f"Exportováno: {fn}", 5000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Export selhal", str(e))

    def generate_gcode(self):
        issues = validate(self.stack.project, self.cfg)
        if has_errors(issues):
            txt = "\n".join(str(i) for i in issues if i.level == "error")
            if QMessageBox.question(self, "Projekt má chyby", f"{txt}\n\nPřesto generovat G-code?") != QMessageBox.Yes:
                return
        try:
            text, tp, rep = generate_gcode(self.stack.project, self.cfg)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "CAM selhal", str(e))
            return
        if not rep.ok:
            QMessageBox.critical(self, "G-code neprošel kontrolou", "\n".join(rep.errors[:20]))
            return
        base = (self.path.stem if self.path else "program") + ".ngc"
        fn, _ = QFileDialog.getSaveFileName(self, "Uložit G-code", base, "LinuxCNC (*.ngc)")
        if not fn:
            return
        Path(fn).write_text(text, encoding="utf-8")
        self.a_tp.setChecked(True)
        self._toggle_toolpaths(True)
        ext = ", ".join(f"{a} {lo:g}…{hi:g}" for a, (lo, hi) in rep.extents.items())
        msg = (f"Uloženo: {fn}\n{len(text.splitlines())} řádků, max. posuv {rep.max_feed:g} mm/min\n"
               f"Rozsah drah: {ext}\n{rep.rs274}")
        if tp.warnings or rep.warnings:
            msg += "\n\nVarování:\n" + "\n".join(tp.warnings + rep.warnings)
        QMessageBox.information(self, "G-code vygenerován", msg)

    # -------------------------------------------------------------- AI
    def _selection_context(self) -> str | None:
        if not self.selected:
            return None
        import json
        f = self.stack.project.get(self.selected)
        return json.dumps({"id": f.id, "type": f.type, "name": f.name, "params": f.params}, ensure_ascii=False)

    def _make_session(self, panel: ChatPanel):
        from ..ai.agent import AgentSession
        from ..ai.tools import ToolContext

        ctx = ToolContext(self.stack, self.cfg, select=self.select)
        return AgentSession(ctx, self.runner, panel.cb_text, panel.cb_tool, panel.cb_done)

    def closeEvent(self, e):
        if not self._confirm_discard():
            e.ignore()
            return
        self.chat.close_session()
        self.viewer.close()
        super().closeEvent(e)
