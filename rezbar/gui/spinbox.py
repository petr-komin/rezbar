"""Číselná pole, do kterých se dobře píše.

- po kliknutí nebo Tabu se celý obsah označí, takže psaní ho přepíše (žádné mazání nul);
- desetinná tečka i čárka (tečka z numerické klávesnice funguje i v české lokalizaci);
- zobrazuje se bez zbytečných nul na konci (0.25, ne 0,250);
- kolečko myši mění hodnotu jen v poli, do kterého se kliklo – při posouvání formuláře nic nepřepíše.
"""
from __future__ import annotations

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox

_C = QLocale.c()
_C.setNumberOptions(QLocale.OmitGroupSeparator | QLocale.RejectGroupSeparator)


class _Comfort:
    def _setup(self):
        self.setLocale(_C)
        self.setFocusPolicy(Qt.StrongFocus)

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        if ev.reason() in (Qt.MouseFocusReason, Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason):
            QTimer.singleShot(0, self.selectAll)  # až po kliknutí, jinak by ho klik zrušil

    def wheelEvent(self, ev):
        if self.hasFocus():
            super().wheelEvent(ev)
        else:
            ev.ignore()  # posune formulář místo změny hodnoty


class DoubleSpinBox(_Comfort, QDoubleSpinBox):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._setup()

    def validate(self, text, pos):
        return super().validate(text.replace(",", "."), pos)

    def fixup(self, text):
        return super().fixup(text.replace(",", "."))

    def valueFromText(self, text):
        return super().valueFromText(text.replace(",", "."))

    def textFromValue(self, v):
        s = f"{v:.{self.decimals()}f}"
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return "0" if s in ("-0", "") else s


class SpinBox(_Comfort, QSpinBox):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._setup()
