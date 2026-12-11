"""Inspektor parametrů vybraného prvku (nebo polotovaru a CAM, když není nic vybráno)."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QLineEdit,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from ..cam.machine import MachineConfig
from ..model.commands import MoveFeature, SetCam, SetStock, UpdateParams
from ..model.features import FEATURE_TYPES, ParamSpec
from .spinbox import DoubleSpinBox, SpinBox


def make_editor(spec: ParamSpec, value, on_commit, project=None, fid=None):
    """Editor jedné hodnoty podle ParamSpec; `on_commit(name, value)` při potvrzení."""
    if spec.kind == "float":
        e = DoubleSpinBox()
        e.setDecimals(3)
        e.setRange(spec.min if spec.min is not None else -1e6, spec.max if spec.max is not None else 1e6)
        e.setSuffix(f" {spec.unit}" if spec.unit else "")
        e.setValue(float(value))
        e.setKeyboardTracking(False)
        e.valueChanged.connect(lambda v: on_commit(spec.name, v))
    elif spec.kind == "int":
        e = SpinBox()
        e.setRange(int(spec.min if spec.min is not None else -10**6), int(spec.max if spec.max is not None else 10**6))
        e.setSuffix(f" {spec.unit}" if spec.unit else "")
        e.setValue(int(value))
        e.setKeyboardTracking(False)
        e.valueChanged.connect(lambda v: on_commit(spec.name, v))
    elif spec.kind == "bool":
        e = QCheckBox()
        e.setChecked(bool(value))
        e.toggled.connect(lambda v: on_commit(spec.name, v))
    else:  # ref na jiné kolo
        e = QComboBox()
        e.addItem("—", None)
        for f in project.features:
            if f.type == "gear" and f.id != fid:
                e.addItem(f"{f.id} ({f.params['teeth']} z.)", f.id)
        i = e.findData(value)
        e.setCurrentIndex(max(0, i))
        e.currentIndexChanged.connect(lambda _i: on_commit(spec.name, e.currentData()))
    if spec.help:
        e.setToolTip(spec.help)
    return e


class Inspector(QScrollArea):
    """Volá `execute(command)`; na změnu modelu reaguje voláním `refresh`."""

    commandRequested = Signal(object)

    def __init__(self, cfg: MachineConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.setWidgetResizable(True)
        self._project = None
        self._fid = None
        self._building = False
        self.setMinimumWidth(290)

    # -------------------------------------------------------------- stavba
    def refresh(self, project, fid: str | None) -> None:
        # nepřestavovat formulář, když uživatel právě edituje stejný prvek
        self._project, self._fid = project, fid
        self._building = True
        w = QWidget()
        lay = QVBoxLayout(w)
        if fid and project.find(fid):
            self._build_feature(lay, project, project.get(fid))
        else:
            self._build_stock(lay, project)
        lay.addStretch(1)
        # starý formulář smazat až po doběhnutí aktuální události – jinak Qt
        # pokračuje v keyPressEvent už smazaného spinboxu (SIGSEGV)
        old = self.takeWidget()
        self.setWidget(w)
        if old is not None:
            old.hide()
            old.deleteLater()
        self._building = False

    def _emit(self, cmd) -> None:
        """Příkaz spustit až po návratu z obsluhy události editoru."""
        QTimer.singleShot(0, lambda: self.commandRequested.emit(cmd))

    def _editor(self, spec: ParamSpec, value, on_commit, project=None, fid=None):
        return make_editor(spec, value, on_commit, project, fid)

    def _build_feature(self, lay, project, f) -> None:
        ft = FEATURE_TYPES[f.type]
        title = QLabel(f"<b>{ft.label}</b> &nbsp; <span style='color:gray'>{f.id}</span>")
        lay.addWidget(title)

        def commit(name, value):
            if self._building:
                return
            if name in ("x", "y", "rotation"):
                self._emit(MoveFeature(f.id, **{name: value}))
            elif f.params.get(name) != value:
                self._emit(UpdateParams(f.id, {name: value}))

        basic = QGroupBox("Parametry")
        form = QFormLayout(basic)
        name = QLineEdit(f.name)
        name.editingFinished.connect(lambda: (not self._building and name.text() != f.name)
                                     and self._emit(UpdateParams(f.id, {"name": name.text()})))
        form.addRow("Název", name)
        adv = QGroupBox("Pokročilé")
        adv.setCheckable(True)
        adv.setChecked(False)
        aform = QFormLayout(adv)
        adv_widgets = []
        for spec in ft.params:
            e = self._editor(spec, f.params.get(spec.name, spec.default), commit, project, f.id)
            if spec.advanced:
                aform.addRow(spec.label, e)
                adv_widgets.append(e)
            else:
                form.addRow(spec.label, e)
        lay.addWidget(basic)

        pos = QGroupBox("Umístění (rozložení pro frézování)")
        pform = QFormLayout(pos)
        for key, label, unit in (("x", "X", "mm"), ("y", "Y", "mm"), ("rotation", "Natočení", "°")):
            sp = ParamSpec(key, label, "float", getattr(f, key), -1e5, 1e5, unit)
            pform.addRow(label, self._editor(sp, getattr(f, key), commit))
        lay.addWidget(pos)

        for w_ in adv_widgets:
            w_.setVisible(False)
        adv.toggled.connect(lambda on: [w_.setVisible(on) for w_ in adv_widgets])
        reset = QPushButton("Vrátit výchozí")
        reset.clicked.connect(lambda: self._emit(
            UpdateParams(f.id, {s.name: s.default for s in ft.params if s.advanced})))
        aform.addRow(reset)
        adv_widgets.append(reset)
        reset.setVisible(False)
        lay.addWidget(adv)

        if ft.info:
            info = ft.info(f, project)
            box = QGroupBox("Vypočteno")
            iform = QFormLayout(box)
            for k, v in info.items():
                lbl = QLabel(f"{v}")
                lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                iform.addRow(k.replace("_", " ").capitalize(), lbl)
            lay.addWidget(box)

    def _build_stock(self, lay, project) -> None:
        lay.addWidget(QLabel("<b>Polotovar a obrábění</b><br><span style='color:gray'>Vyberte prvek ve stromu "
                             "nebo v náhledu pro úpravu jeho parametrů.</span>"))
        st = project.stock
        box = QGroupBox("Polotovar")
        form = QFormLayout(box)

        def stock_commit(name, value):
            if not self._building and getattr(st, name) != value:
                self._emit(SetStock({name: value}))

        for key, label in (("width", "Šířka (X)"), ("height", "Výška (Y)"), ("thickness", "Tloušťka (Z)")):
            form.addRow(label, self._editor(ParamSpec(key, label, "float", 0, 1, 5000, "mm"), getattr(st, key), stock_commit))
        mat = QComboBox()
        for k, m in self.cfg.materials.items():
            mat.addItem(m.name, k)
        mat.setCurrentIndex(max(0, mat.findData(st.material)))
        mat.currentIndexChanged.connect(lambda _i: stock_commit("material", mat.currentData()))
        form.addRow("Materiál", mat)
        lay.addWidget(box)

        cam = project.cam
        zbox = QGroupBox("Nula obrobku (G54)")
        zl = QVBoxLayout(zbox)
        from ..cam.zero import WorkZero
        from .zero_widget import ZeroWidget

        try:
            tool_d = self.cfg.tool(cam.tool).diameter
        except KeyError:
            tool_d = 0.0
        zw = ZeroWidget(WorkZero(cam.zero_xy, cam.zero_z, cam.zero_touch), tool_d)

        def zero_commit(z):
            if not self._building:
                self._emit(SetCam({"zero_xy": z.xy, "zero_z": z.z, "zero_touch": z.touch}))

        zw.changed.connect(zero_commit)
        zl.addWidget(zw)
        lay.addWidget(zbox)

        cbox = QGroupBox("Obrábění")
        cform = QFormLayout(cbox)

        def cam_commit(name, value):
            if not self._building and getattr(cam, name) != value:
                self._emit(SetCam({name: value}))

        tool = QComboBox()
        for t in self.cfg.tools:
            tool.addItem(f"{t.id} – {t.name}", t.id)
        tool.setCurrentIndex(max(0, tool.findData(cam.tool)))
        tool.currentIndexChanged.connect(lambda _i: cam_commit("tool", tool.currentData()))
        cform.addRow("Nástroj", tool)
        for spec in (
            ParamSpec("allowance", "Přídavek na dokončení", "float", 0.3, 0, 3, "mm"),
            ParamSpec("spring_pass", "Jiskrový průchod", "bool", False),
            ParamSpec("tabs", "Můstky", "bool", True),
            ParamSpec("tab_count", "Počet můstků (0 = auto)", "int", 0, 0, 20),
            ParamSpec("tab_width", "Šířka můstku", "float", 4, 0.5, 30, "mm"),
            ParamSpec("tab_height", "Výška můstku", "float", 1.5, 0.2, 20, "mm"),
            ParamSpec("overcut", "Prořez pod polotovar", "float", 0.3, 0, 3, "mm"),
        ):
            cform.addRow(spec.label, self._editor(spec, getattr(cam, spec.name), cam_commit))
        mat_ = self.cfg.material(st.material)
        t = self.cfg.tool(cam.tool) if any(x.id == cam.tool for x in self.cfg.tools) else None
        if t:
            cform.addRow(QLabel(f"<span style='color:gray'>Posuv {mat_.feed:g} mm/min, zanoření {mat_.plunge:g}, "
                                f"záběr {mat_.stepdown_factor * t.diameter:g} mm, max. stroj "
                                f"{self.cfg.machine.max_feed:g} mm/min</span>"))
        lay.addWidget(cbox)
