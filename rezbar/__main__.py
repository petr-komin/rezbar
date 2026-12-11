"""Spuštění: python -m rezbar [projekt.json]; rezbar --install-desktop přidá spouštěč do menu."""
import sys
from pathlib import Path

ICON = Path(__file__).parent / "gui" / "icons" / "rezbar.svg"


def _crash_log():
    """Při pádu (SIGSEGV apod.) zapíše Pythonovou stopu všech vláken do ~/.cache/rezbar/crash.log."""
    import datetime
    import faulthandler

    d = Path.home() / ".cache" / "rezbar"
    d.mkdir(parents=True, exist_ok=True)
    f = open(d / "crash.log", "a", encoding="utf-8")  # noqa: SIM115 - musí zůstat otevřený
    f.write(f"\n=== start {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
    f.flush()
    faulthandler.enable(file=f, all_threads=True)
    return f


def install_desktop() -> int:
    """Zapíše ~/.local/share/applications/rezbar.desktop a ikonu, aby panel a menu ukazovaly ikonu rezbaru."""
    import shutil

    share = Path.home() / ".local" / "share"
    icon_dir = share / "icons" / "hicolor" / "scalable" / "apps"
    icon_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON, icon_dir / "rezbar.svg")
    exe = shutil.which("rezbar") or f"{sys.executable} -m rezbar"
    app_dir = share / "applications"
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "rezbar.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=rezbar\n"
        "Comment=CNC nástroj pro dřevěné automaty – ozubená kola, spoje, reliéfy\n"
        f"Exec={exe} %f\nIcon=rezbar\nTerminal=false\nCategories=Graphics;Engineering;\n"
        "StartupWMClass=rezbar\n", encoding="utf-8")
    print(f"Spouštěč: {app_dir / 'rezbar.desktop'}\nIkona: {icon_dir / 'rezbar.svg'}")
    return 0


def main() -> int:
    if sys.argv[1:2] == ["--install-desktop"]:
        return install_desktop()
    _log = _crash_log()  # noqa: F841 - drží soubor otevřený
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .gui.main_window import MainWindow
    from .model.project import Project

    app = QApplication(sys.argv)
    app.setApplicationName("rezbar")
    app.setDesktopFileName("rezbar")  # panel spáruje okno se spouštěčem rezbar.desktop
    app.setWindowIcon(QIcon(str(ICON)))
    w = MainWindow()
    if len(sys.argv) > 1:
        w.path = Path(sys.argv[1])
        w.stack.reset(Project.load(w.path))
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
