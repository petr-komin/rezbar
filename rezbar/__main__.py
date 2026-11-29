"""Spuštění: python -m rezbar [projekt.json]"""
import sys


def _crash_log():
    """Při pádu (SIGSEGV apod.) zapíše Pythonovou stopu všech vláken do ~/.cache/rezbar/crash.log."""
    import datetime
    import faulthandler
    from pathlib import Path

    d = Path.home() / ".cache" / "rezbar"
    d.mkdir(parents=True, exist_ok=True)
    f = open(d / "crash.log", "a", encoding="utf-8")  # noqa: SIM115 - musí zůstat otevřený
    f.write(f"\n=== start {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
    f.flush()
    faulthandler.enable(file=f, all_threads=True)
    return f


def main() -> int:
    _log = _crash_log()  # noqa: F841 - drží soubor otevřený
    from PySide6.QtWidgets import QApplication

    from .gui.main_window import MainWindow
    from .model.project import Project

    app = QApplication(sys.argv)
    app.setApplicationName("rezbar")
    w = MainWindow()
    if len(sys.argv) > 1:
        from pathlib import Path
        w.path = Path(sys.argv[1])
        w.stack.reset(Project.load(w.path))
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
