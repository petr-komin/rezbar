"""Volba nuly obrobku: mřížka 3×3 (pohled shora na obrobek), Z0 a nájezd frézou na hranu."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QToolButton,
                               QVBoxLayout, QWidget)

from ..cam.zero import ANCHOR_LABEL, ANCHORS, Z_LABEL, WorkZero, describe

GLYPH = {"LB": "↖", "CB": "↑", "RB": "↗", "LC": "←", "CC": "●", "RC": "→", "LF": "↙", "CF": "↓", "RF": "↘"}


class ZeroWidget(QWidget):
    changed = Signal(object)  # WorkZero

    def __init__(self, zero: WorkZero, tool_d: float = 0.0, anchors=None, allow_bottom: bool = True,
                 touch_text: str = "Nulu hledám dotykem boku frézy na hranu", parent=None):
        super().__init__(parent)
        self._tool_d = tool_d
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        grid_w = QWidget()
        grid = QGridLayout(grid_w)
        grid.setSpacing(1)
        grid.setContentsMargins(0, 0, 0, 0)
        grid_w.setStyleSheet("QToolButton { min-width: 26px; min-height: 22px; }"
                             "QToolButton:checked { background: #ff8c2a; color: black; }")
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self._btn = {}
        for i, a in enumerate(ANCHORS):
            b = QToolButton()
            b.setText(GLYPH[a])
            b.setCheckable(True)
            b.setToolTip(ANCHOR_LABEL[a] + " (pohled shora, přední hrana dole)")
            b.setEnabled(anchors is None or a in anchors)
            self.group.addButton(b, i)
            grid.addWidget(b, i // 3, i % 3)
            self._btn[a] = b
        self._btn[zero.xy].setChecked(True)
        row.addWidget(grid_w)
        side = QVBoxLayout()
        self.zcombo = QComboBox()
        for k, label in Z_LABEL.items():
            if k == "top" or allow_bottom:
                self.zcombo.addItem(f"Z0 = {label}", k)
        self.zcombo.setCurrentIndex(max(0, self.zcombo.findData(zero.z)))
        self.zcombo.setEnabled(self.zcombo.count() > 1)
        side.addWidget(self.zcombo)
        self.touch = QCheckBox(touch_text)
        self.touch.setChecked(zero.touch)
        self.touch.setToolTip("Osa frézy pak stojí o poloměr frézy vedle hrany, mimo materiál – program to "
                              "započítá. Bez zaškrtnutí je nula přímo na hraně (dotykový hrot, hledač hran).")
        side.addWidget(self.touch)
        side.addStretch(1)
        row.addLayout(side, 1)
        lay.addLayout(row)
        self.desc = QLabel()
        self.desc.setWordWrap(True)
        self.desc.setStyleSheet("color: gray")
        lay.addWidget(self.desc)
        self.group.idToggled.connect(lambda _i, on: on and self._emit())
        self.zcombo.currentIndexChanged.connect(lambda _i: self._emit())
        self.touch.toggled.connect(lambda _v: self._emit())
        self._update_desc()

    def value(self) -> WorkZero:
        return WorkZero(ANCHORS[self.group.checkedId()], self.zcombo.currentData(), self.touch.isChecked())

    def set_value(self, zero: WorkZero) -> None:
        for w in (self.group, self.zcombo, self.touch):
            w.blockSignals(True)
        self._btn[zero.xy].setChecked(True)
        self.zcombo.setCurrentIndex(max(0, self.zcombo.findData(zero.z)))
        self.touch.setChecked(zero.touch)
        for w in (self.group, self.zcombo, self.touch):
            w.blockSignals(False)
        self._update_desc()

    def set_tool_diameter(self, d: float) -> None:
        self._tool_d = d
        self._update_desc()

    def _update_desc(self):
        z = self.value()
        self.touch.setEnabled(z.xy != "CC")
        self.desc.setText("Nula G54: " + describe(z, self._tool_d))

    def _emit(self):
        self._update_desc()
        self.changed.emit(self.value())
