"""Panel chatu s AI."""
from __future__ import annotations

import html
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTextBrowser, QVBoxLayout,
                               QWidget)


class MainThreadRunner(QObject):
    """Spustí funkci v hlavním vlákně Qt a počká na výsledek (pro nástroje AI)."""

    _call = Signal(object)

    def __init__(self):
        super().__init__()
        self._call.connect(self._invoke, Qt.BlockingQueuedConnection)

    @Slot(object)
    def _invoke(self, job):
        fn, box = job
        try:
            box["result"] = fn()
        except Exception as e:  # noqa: BLE001
            box["result"] = {"ok": False, "error": str(e)}

    def __call__(self, fn: Callable[[], Any]) -> Any:
        if threading.current_thread() is threading.main_thread():
            return fn()
        box: dict = {}
        self._call.emit((fn, box))
        return box.get("result")


class _Input(QPlainTextEdit):
    submitted = Signal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not (e.modifiers() & Qt.ShiftModifier):
            self.submitted.emit()
            return
        super().keyPressEvent(e)


class ChatPanel(QWidget):
    # signály z vlákna agenta → bezpečně do GUI
    _text = Signal(str)
    _tool = Signal(str, str)
    _done = Signal(object)

    def __init__(self, session_factory: Callable[["ChatPanel"], Any], selection_context: Callable[[], str | None],
                 parent=None):
        super().__init__(parent)
        self._factory = session_factory
        self._selection = selection_context
        self._session = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.log = QTextBrowser()
        self.log.setOpenExternalLinks(False)
        self.log.setHtml("<p style='color:gray'>Napište, co chcete vytvořit, např. „Udělej dvě kola s převodem 2:1, "
                         "modul 4, tloušťka 12 mm, díry 8 mm.“<br>Vybraný prvek se posílá jako kontext "
                         "(„zvětši tohle kolo o 4 zuby“). Enter = odeslat, Shift+Enter = nový řádek.</p>")
        lay.addWidget(self.log, 1)
        self.input = _Input()
        self.input.setPlaceholderText("Zpráva pro AI…")
        self.input.setFixedHeight(70)
        self.input.submitted.connect(self.send)
        lay.addWidget(self.input)
        row = QHBoxLayout()
        self.status = QLabel("")
        self.status.setStyleSheet("color: gray")
        row.addWidget(self.status, 1)
        self.stop_btn = QPushButton("Zastavit")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.stop_btn)
        self.send_btn = QPushButton("Odeslat")
        self.send_btn.clicked.connect(self.send)
        row.addWidget(self.send_btn)
        lay.addLayout(row)
        self._text.connect(self._append_ai)
        self._tool.connect(self._append_tool)
        self._done.connect(self._finished)

    # callbacky pro AgentSession (volané z jiného vlákna)
    def cb_text(self, t: str):
        self._text.emit(t)

    def cb_tool(self, name: str, args: dict):
        import json
        self._tool.emit(name, json.dumps(args, ensure_ascii=False))

    def cb_done(self, err):
        self._done.emit(err)

    def _append(self, who: str, color: str, body: str):
        self.log.append(f"<p><b style='color:{color}'>{who}:</b> {body}</p>")
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _append_ai(self, t: str):
        from PySide6.QtGui import QTextDocument

        doc = QTextDocument()
        doc.setMarkdown(t)
        body = doc.toHtml()
        start, end = body.find("<body"), body.rfind("</body>")
        if start >= 0 and end > start:
            body = body[body.find(">", start) + 1:end]
        self.log.append("<p><b style='color:#2a7ab8'>AI:</b></p>" + body)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _append_tool(self, name: str, args: str):
        self.log.append(f"<p style='color:gray; margin-left:12px'>⚙ {html.escape(name)} {html.escape(args)}</p>")

    def add_system(self, text: str):
        self._append("Aplikace", "#b06d00", html.escape(text).replace("\n", "<br>"))

    def send(self):
        text = self.input.toPlainText().strip()
        if not text or (self._session and self._session.busy):
            return
        if self._session is None:
            try:
                self._session = self._factory(self)
            except Exception as e:  # noqa: BLE001
                self.add_system(f"AI nelze spustit: {e}")
                return
        self.input.clear()
        self._append("Vy", "#333", html.escape(text).replace("\n", "<br>"))
        ctx = self._selection()
        self.status.setText("AI pracuje…")
        self.send_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._session.send(text, ctx)

    def stop(self):
        if self._session:
            self._session.interrupt()

    def _finished(self, err):
        self.send_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.status.setText("")
        if err:
            msg = str(err)
            if "not found" in msg.lower() or "cli" in msg.lower():
                msg += "\n(Je nainstalovaný a přihlášený Claude Code CLI? Viz README.)"
            self.add_system(f"Chyba AI: {msg}")

    def close_session(self):
        if self._session:
            self._session.close()
