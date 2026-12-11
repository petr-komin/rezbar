"""Okno samostatných programů převzatých ze zubok-online: prstový spoj, válec, díra.

Každý program má vlastní nulu, kterou si obsluha nastaví ručně na obrobku, takže
nesouvisí s polotovarem a rozvržením projektu. Parametry se pamatují
v ~/.config/rezbar/joints.json.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

import cadquery as cq
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QRadioButton, QScrollArea, QSplitter, QTabWidget, QVBoxLayout, QWidget)

from ..cam.gcode import check_gcode, estimate_time, format_time
from ..cam.machine import MachineConfig
from ..cam.toolpath import toolpath_polylines
from ..joints import kruh, zubok
from ..cam.zero import WorkZero
from .inspector import make_editor
from .zero_widget import ZeroWidget
from .viewer import STOCK, WOOD, Viewer3D

STATE_PATH = Path.home() / ".config" / "rezbar" / "joints.json"

KINDS = [
    ("zubok", "Prstový spoj", zubok.PARAMS, "prstovy_spoj"),
    ("zubok_t", "Prstový spoj – trochoida", zubok.PARAMS_T, "prstovy_spoj"),
    ("valec", "Válec", kruh.PARAMS["valec"], "valec"),
    ("dira", "Díra", kruh.PARAMS["dira"], "dira"),
]

HELP = {
    "zubok": "Prkno stojí čelem nahoru, X podél šířky, Y přes tloušťku, Z0 = čelo. Vznikají dva programy: "
             "prkno A a prkno B posunuté o jeden zub.",
    "zubok_t": "Stejný spoj, hrubování celou délkou břitu: fréza jde na plnou hloubku mimo prkno a drážku "
               "ukusuje smyčkami s malým bočním záběrem z obou ploch ke středu. Pak se dokončí stěny. "
               "Opotřebí celý břit, ne jen špičku. Dva programy: prkno A a B.",
    "valec": "Kolem válce se vyfrézuje drážka široká jednu frézu, oběh G2 (sousledně). Z0 = povrch.",
    "dira": "Drážka široká jednu frézu, vnější stěna je hotová díra, špunt uprostřed je odpad. "
            "Oběh G3 (sousledně). Z0 = povrch.",
}
ZUBOK = ("zubok", "zubok_t")
METODA = {"zubok": None, "zubok_t": "trochoida"}
DEFAULT_ZERO = {"zubok": zubok.DEFAULT_ZERO, "zubok_t": zubok.DEFAULT_ZERO, "valec": WorkZero("CC"), "dira": WorkZero("CC")}


def safe_filename(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"\s+", "_", s.strip())
    s = re.sub(r"[^A-Za-z0-9_\-]", "", s).lstrip(".")[:64]
    return s or "program"


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


# ------------------------------------------------------------------ náhledová tělesa
def _box(x0, x1, y0, y1, z0, z1) -> cq.Shape:
    return cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0))


def _cyl(r, z0, z1) -> cq.Shape:
    return cq.Solid.makeCylinder(r, z1 - z0, cq.Vector(0, 0, z0))


def zubok_shapes(res: zubok.ZubokResult, board: str, prken: int = 1) -> list:
    x0, x1, y0, y1, zh, _ = res.board
    h = -zh
    t = (y1 - y0) / max(prken, 1)
    out = []
    for k in range(max(prken, 1)):  # prkénka přitisknutá k sobě, každé zvlášť
        base = _box(x0, x1, y0 + k * t, y0 + (k + 1) * t, -h - max(h, 10.0), 0.0)
        for s0, s1 in (res.slots_a if board == "a" else res.slots_b):
            a, b = max(s0, x0 - 1), min(s1, x1 + 1)
            if b > a:
                base = base.cut(_box(a, b, y0 - 1, y1 + 1, -h, 1.0))
        out.append((base, WOOD, 1.0))
    return out


def kruh_shapes(kind: str, res: kruh.KruhResult, d: float, zero: WorkZero = WorkZero("CC"),
                center=(0.0, 0.0)) -> list:
    R, h = res.r_hotovy, res.hloubka
    half = (res.rc + d / 2 if kind == "valec" else R) + 6
    # obrobek sahá až k hraně, od které se měří poloha středu
    sx, sy = center
    x0 = -sx if zero.xy[0] == "L" else -half
    x1 = sx if zero.xy[0] == "R" else half
    y0 = -sy if zero.xy[1] == "F" else -half
    y1 = sy if zero.xy[1] == "B" else half
    board = _box(x0, x1, y0, y1, -h - 3, 0.0)
    if kind == "valec":
        ring = _cyl(R + d, -h, 1.0).cut(_cyl(R, -h - 1, 2.0))
        return [(board.cut(ring), WOOD, 1.0)]
    out = [(board.cut(_cyl(R, -h, 1.0)), WOOD, 1.0)]
    if R - d > 0.05:
        out.append((_cyl(R - d, -h, 0.0), STOCK, 0.45))  # odpad
    return out


# ------------------------------------------------------------------ okno
class _Tab(QWidget):
    def __init__(self, dlg: "JointsDialog", kind: str, label: str, params, default_name: str, state: dict):
        super().__init__()
        self.dlg, self.kind, self.params = dlg, kind, params
        st = state.get(kind, {})
        self.values = {p.name: p.coerce(st.get(p.name, p.default)) for p in params}
        self.target: Path | None = Path(st["_soubor"]) if st.get("_soubor") else None  # bez přípony a _a/_b
        lay = QVBoxLayout(self)
        intro = QLabel(HELP[kind])
        intro.setWordWrap(True)
        intro.setStyleSheet("color: gray")
        lay.addWidget(intro)
        form = QFormLayout()
        self.name = QLineEdit(st.get("nazev", default_name.replace("_", " ")))
        self.name.editingFinished.connect(self._changed)
        form.addRow("Název", self.name)
        self.editors = {}
        for p in params:
            e = make_editor(p, self.values[p.name], self._set)
            self.editors[p.name] = e
            form.addRow(p.label, e)
        if kind not in ZUBOK:
            for p in kruh.POSITION:
                self.values[p.name] = p.coerce(st.get(p.name, p.default))
                e = make_editor(p, self.values[p.name], self._set)
                self.editors[p.name] = e
                form.addRow(p.label, e)
        lay.addLayout(form)
        zbox = QGroupBox("Nula obrobku (nastavuje se ručně na stroji)")
        zl = QVBoxLayout(zbox)
        zs = st.get("_zero") or {}
        try:
            zero = WorkZero(zs.get("xy", DEFAULT_ZERO[kind].xy), zs.get("z", "top"),
                            bool(zs.get("touch", DEFAULT_ZERO[kind].touch)))
        except ValueError:
            zero = DEFAULT_ZERO[kind]
        self.zero_w = ZeroWidget(zero, self.values["freza"], allow_bottom=False,
                                 touch_text="Nulu hledám dotykem boku frézy na hranu")
        self.zero_w.changed.connect(lambda _z: self._changed())
        zl.addWidget(self.zero_w)
        lay.addWidget(zbox)
        if kind in ZUBOK:
            row = QHBoxLayout()
            row.addWidget(QLabel("Náhled:"))
            self.board_group = QButtonGroup(self)
            for i, (k, t) in enumerate((("a", "prkno A"), ("b", "prkno B"))):
                rb = QRadioButton(t)
                rb.setChecked(i == 0)
                self.board_group.addButton(rb, i)
                row.addWidget(rb)
            row.addStretch(1)
            self.board_group.idToggled.connect(lambda _i, on: on and self.dlg.refresh(reset_view=False))
            lay.addLayout(row)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        lay.addWidget(self.info)
        row = QHBoxLayout()
        if kind in ZUBOK:
            yml = QPushButton("Načíst .yml…")
            yml.setToolTip("Parametry ze souboru zubok-online")
            yml.clicked.connect(self.load_yml)
            row.addWidget(yml)
        row.addStretch(1)
        self.update_btn = QPushButton("Aktualizovat")
        self.update_btn.setDefault(True)
        self.update_btn.clicked.connect(lambda: self.save(ask=False))
        row.addWidget(self.update_btn)
        save_as = QPushButton("Uložit jako…")
        save_as.setToolTip("Uložit G-code (a u prstového spoje i .yml) pod novým názvem")
        save_as.clicked.connect(lambda: self.save(ask=True))
        row.addWidget(save_as)
        lay.addLayout(row)
        self.saved = QLabel()
        self.saved.setWordWrap(True)
        self.saved.setStyleSheet("color: gray")
        lay.addWidget(self.saved)
        self._show_target()
        lay.addStretch(1)
        self._enable_strategy()
        if kind not in ZUBOK:
            z = self.zero_w.value()
            self.editors["stred_x"].setEnabled(z.xy[0] != "C")
            self.editors["stred_y"].setEnabled(z.xy[1] != "C")

    @property
    def board(self) -> str:
        return "b" if self.kind in ZUBOK and self.board_group.checkedId() == 1 else "a"

    def _set(self, name, value):
        self.values[name] = value
        if name == "freza":
            self.zero_w.set_tool_diameter(value)
        self._changed()

    def _enable_strategy(self):
        if self.kind != "zubok":
            return
        nova = bool(self.values.get("nova_draha"))
        for k in zubok.NEW_ONLY:
            self.editors[k].setEnabled(nova)
        self.editors["hloubka_zubu"].setEnabled(not nova)
        self.editors["posuv"].setEnabled(not nova)

    def _changed(self):
        self._enable_strategy()
        if self.kind not in ZUBOK:
            off_center = self.zero_w.value().xy != "CC"
            z = self.zero_w.value()
            self.editors["stred_x"].setEnabled(off_center and z.xy[0] != "C")
            self.editors["stred_y"].setEnabled(off_center and z.xy[1] != "C")
        self.dlg.remember()
        self.dlg.schedule_refresh()

    def state(self) -> dict:
        z = self.zero_w.value()
        return {"nazev": self.name.text(), **self.values, "_zero": {"xy": z.xy, "z": z.z, "touch": z.touch},
                "_soubor": str(self.target) if self.target else None}

    def _files(self, stem: Path) -> list[str]:
        names = [f"{stem.name}_a.ngc", f"{stem.name}_b.ngc", f"{stem.name}.yml"] if self.kind in ZUBOK \
            else [f"{stem.name}.ngc"]
        return names

    def _show_target(self, note: str = ""):
        if self.target is None:
            self.update_btn.setEnabled(False)
            self.update_btn.setToolTip("Nejdřív uložte jako… – pak se bude přepisovat ten soubor")
            self.saved.setText(note or "Zatím neuloženo.")
            return
        self.update_btn.setEnabled(True)
        files = ", ".join(self._files(self.target))
        self.update_btn.setToolTip(f"Přepsat bez ptaní: {files} v {self.target.parent}")
        self.saved.setText(note or f"Aktualizovat přepíše: {files}<br>ve složce {self.target.parent}")

    @property
    def center(self):
        return (self.values.get("stred_x", 0.0), self.values.get("stred_y", 0.0))

    def check(self):
        if self.kind in ZUBOK:
            return zubok.check(self.values, self.dlg.cfg, METODA[self.kind])
        errors, warnings = kruh.check(self.kind, self.values, self.dlg.cfg)
        z = self.zero_w.value()
        p = kruh.coerce(self.kind, self.values)
        outer = (p["prumer_valce"] / 2 + p["freza"]) if self.kind == "valec" else p["prumer_diry"] / 2
        for axis, i, key in (("X", 0, "stred_x"), ("Y", 1, "stred_y")):
            if z.xy[i] != "C" and self.values[key] < outer:
                warnings.append(f"Střed je jen {self.values[key]:g} mm od hrany v {axis}, drážka (R{outer:g}) "
                                "přejede přes hranu obrobku.")
        return errors, warnings

    def build(self):
        """(G-code programy {přípona: text}, dráha pro náhled, tělesa, souhrn, nula v souřadnicích náhledu)."""
        cfg = self.dlg.cfg
        nazev = self.name.text() or self.kind
        zero = self.zero_w.value()
        if self.kind in ZUBOK:
            ta, tb, res = zubok.gcode(self.values, cfg, nazev, zero, METODA[self.kind])
            tp = res.a if self.board == "a" else res.b
            zp = zubok.zero_offset(res, zero)
            summary = [f"Šířka zubu <b>{res.sirka_zubku:.3f} mm</b>",
                       f"Odhad doby: prkno A {format_time(estimate_time(res.a, cfg))}, "
                       f"prkno B {format_time(estimate_time(res.b, cfg))}"]
            p = zubok.coerce(self.values)
            if self.kind == "zubok_t":
                p["nova_draha"] = True
            if p["nova_draha"]:
                ty, hz = zubok.geometry(p)
                summary.insert(1, f"Hloubka zubu {hz:g} mm, drážka přes {p['prken']} × {p['tloustka_prkna']:g} = "
                                  f"{ty:g} mm, šířka řezu {zubok.cut_diameter(p):g} mm")
            if p["nova_draha"]:
                metoda = METODA[self.kind] or "pasy"
                c = zubok.cutting_data(self.values, cfg, metoda)
                txt = (f"Hrubování: tříska <b>{c.hex:.3f} mm</b> (posuv na břit {c.fz:.3f} mm při "
                       f"{c.rpm:.0f} ot/min), záběr až {c.angle:.0f}°, hloubka {c.ap:g} mm")
                if c.advance is not None:
                    txt += f", postup smyčkami {c.advance:.0f} mm/min"
                txt += (f"<br>Odhad: síla {c.force:.1f} N, průhyb špičky {c.deflection * 1000:.0f} µm, "
                        f"výkon v řezu {c.power:.0f} W")
                summary.insert(2, txt)
                self.cut_warnings = c.warnings
            else:
                self.cut_warnings = []
            prken = p["prken"] if p["nova_draha"] else 1
            return {"_a": ta, "_b": tb}, tp, zubok_shapes(res, self.board, prken), summary, zp
        text, res = kruh.gcode(self.kind, self.values, cfg, nazev, zero, self.center)
        zp = kruh.zero_offset(zero, *self.center, self.values["freza"] / 2)
        summary = [f"Dráha středu frézy R{res.rc:g} mm",
                   f"Odhad doby: {format_time(estimate_time(res.tp, cfg))}"]
        return {"": text}, res.tp, kruh_shapes(self.kind, res, self.values["freza"], zero, self.center), summary, zp

    def load_yml(self):
        fn, _ = QFileDialog.getOpenFileName(self, "Parametry zubok-online", str(Path.home()), "YAML (*.yml *.yaml)")
        if not fn:
            return
        try:
            data = zubok.load_yml(fn)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Načtení selhalo", str(e))
            return
        if "nazev" in data:
            self.name.setText(data.pop("nazev"))
        self.target = Path(fn).with_suffix("")
        self._show_target()
        zero = data.pop("_zero", None)
        data.pop("_metoda", None)
        specs = {p.name: p for p in self.params}
        for k, v in data.items():
            spec = specs.get(k)
            if spec is None:  # parametr jiné metody (např. krok vnoření u trochoidy)
                continue
            self.values[k] = spec.coerce(v)
            e = self.editors[k]
            e.blockSignals(True)
            if hasattr(e, "setChecked"):
                e.setChecked(bool(self.values[k]))
            else:
                e.setValue(self.values[k])
            e.blockSignals(False)
        self.zero_w.set_tool_diameter(self.values["freza"])
        if zero is not None:
            self.zero_w.set_value(zero)
        self._changed()

    def save(self, ask: bool = True):
        """ask=False (Aktualizovat): přepíše naposledy uložené / načtené soubory bez dotazu."""
        errors, _ = self.check()
        if errors:
            QMessageBox.warning(self, "Nelze uložit", "\n".join(errors))
            return
        programs, *_ = self.build()
        if ask or self.target is None:
            base = safe_filename(self.name.text())
            start = str(Path(self.dlg.last_dir or Path.home()) / f"{base}.ngc")
            fn, _ = QFileDialog.getSaveFileName(self, "Uložit G-code", start, "LinuxCNC (*.ngc)")
            if not fn:
                return
            p = Path(fn)
        else:
            p = self.target.with_name(self.target.name + ".ngc")
        stem = p.stem
        for suffix in ("_a", "_b"):
            if len(programs) > 1 and stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        written, problems = [], []
        for suffix, text in programs.items():
            rep = check_gcode(text, self.dlg.cfg, check_axes=False)
            if not rep.ok:
                problems.extend(rep.errors)
                continue
            out = p.with_name(f"{stem}{suffix}.ngc")
            out.write_text(text, encoding="utf-8")
            written.append(out.name)
        if self.kind in ZUBOK and written:
            yml = p.with_name(f"{stem}.yml")
            try:
                metoda = METODA[self.kind] or ("pasy" if self.values.get("nova_draha") else "zubok")
                zubok.save_yml(yml, self.values, self.name.text(), self.zero_w.value(), metoda)
                written.append(f"{yml.name}  (parametry – „Načíst .yml…“ je obnoví)")
            except OSError as e:
                problems.append(f"Parametry .yml se nepodařilo uložit: {e}")
        self.dlg.last_dir = str(p.parent)
        if written:
            self.target = p.with_name(stem)
            self._show_target(f"Uloženo {datetime.now():%H:%M:%S} do {p.parent}:<br>"
                              + "<br>".join(w.split("  (")[0] for w in written))
        self.dlg.remember()
        if problems:
            QMessageBox.warning(self, "Kontrola G-code", "\n".join(problems[:20]))
        elif written and ask:
            QMessageBox.information(self, "Uloženo", f"Uloženo do {p.parent}:\n" + "\n".join(written)
                                    + "\n\nPříště stačí „Aktualizovat“.")


class JointsDialog(QWidget):
    def __init__(self, cfg: MachineConfig, parent=None):
        super().__init__(parent, Qt.Window)
        self.cfg = cfg
        self.setWindowTitle("rezbar – prstový spoj, válec, díra")
        self.resize(1250, 760)
        state = _load_state()
        self.last_dir = state.get("_last_dir")
        split = QSplitter()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(split)
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(360)
        self.pages = [_Tab(self, k, label, params, name, state) for k, label, params, name in KINDS]
        for page, (_k, label, _p, _n) in zip(self.pages, KINDS):
            sc = QScrollArea()  # dlouhé formuláře (prstový spoj) se posouvají
            sc.setWidgetResizable(True)
            sc.setFrameShape(QScrollArea.NoFrame)
            sc.setWidget(page)
            self.tabs.addTab(sc, label)
        idx = next((i for i, (k, *_r) in enumerate(KINDS) if k == state.get("_tab")), 0)
        self.tabs.setCurrentIndex(idx)
        self.tabs.currentChanged.connect(lambda _i: (self.remember(), self.refresh(reset_view=True)))
        split.addWidget(self.tabs)
        self.viewer = Viewer3D()
        split.addWidget(self.viewer)
        split.setStretchFactor(1, 1)
        self._timer = QTimer(self, singleShot=True, interval=150, timeout=self.refresh)
        QTimer.singleShot(0, lambda: self.refresh(reset_view=True))

    def schedule_refresh(self):
        self._timer.start()

    def remember(self):
        state = {p.kind: p.state() for p in self.pages}
        state["_tab"] = KINDS[self.tabs.currentIndex()][0]
        state["_last_dir"] = self.last_dir
        _save_state(state)

    def refresh(self, reset_view: bool = False):
        page: _Tab = self.pages[self.tabs.currentIndex()]
        errors, warnings = page.check()
        lines = []
        if errors:
            lines += [f"<span style='color:#d33'>✖ {e}</span>" for e in errors]
            page.info.setText("<br>".join(lines))
            self.viewer.show_job([], None, reset_view=reset_view)
            return
        try:
            _programs, tp, shapes, summary, zp = page.build()
        except Exception as e:  # noqa: BLE001
            page.info.setText(f"<span style='color:#d33'>✖ {e}</span>")
            return
        lines += summary
        warnings = warnings + getattr(page, "cut_warnings", [])
        lines += [f"<span style='color:#b08000'>⚠ {w}</span>" for w in warnings]
        page.info.setText("<br>".join(lines))
        self.viewer.show_job(shapes, toolpath_polylines(tp), reset_view=reset_view, zero=zp)

    def closeEvent(self, e):
        self.remember()
        self.viewer.close()
        super().closeEvent(e)
