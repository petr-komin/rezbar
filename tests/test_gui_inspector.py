"""Regrese: Enter ve spinboxu inspektoru nesmí shodit aplikaci (SIGSEGV 29. 11. 2026).

Příkaz vyvolaný z keyPressEvent přestaví inspektor; editor se nesmí smazat,
dokud Qt ještě zpracovává jeho událost.
"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QSpinBox  # noqa: E402

from rezbar.cam.machine import MachineConfig  # noqa: E402
from rezbar.gui.inspector import Inspector  # noqa: E402
from rezbar.model.commands import AddFeature, CommandStack  # noqa: E402


def test_enter_in_spinbox_rebuilds_safely():
    app = QApplication.instance() or QApplication([])
    st = CommandStack()
    fid = st.execute(AddFeature("gear", {}, 100, 100))
    insp = Inspector(MachineConfig())
    st.listeners.append(lambda: insp.refresh(st.project, fid))
    insp.commandRequested.connect(st.execute)
    insp.refresh(st.project, fid)
    insp.show()
    for _ in range(3):
        teeth = next(sb for sb in insp.widget().findChildren(QSpinBox) if sb.value() == st.project.get(fid).params["teeth"])
        teeth.setFocus()
        teeth.lineEdit().selectAll()
        QTest.keyClicks(teeth, str(st.project.get(fid).params["teeth"] + 1))
        QTest.keyClick(teeth, Qt.Key_Return)
        for _ in range(5):
            app.processEvents()
    assert st.project.get(fid).params["teeth"] == 23
