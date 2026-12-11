"""Okno „Reliéf z fotky“: fotka → pozadí → mapa hloubky → tvar → umístění → dráhy → G-code.

Pomalé kroky (AI hloubka, odstranění pozadí, výpočet drah) běží ve vlákně, okno
zůstává ovladatelné. Nastavení se pamatuje v ~/.config/rezbar/relief.json.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
import pyvista as pv
from PIL import Image
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QSlider,
                               QSplitter, QVBoxLayout, QWidget)

from ..cam.gcode import check_gcode, estimate_time, format_time, to_gcode
from ..cam.machine import MachineConfig
from ..cam.toolpath import toolpath_polylines
from ..cam.zero import WorkZero, describe, shift_toolpath, zero_point
from ..relief import cam as rcam
from ..relief import depth as rdepth
from ..relief import heightmap as hm
from .spinbox import DoubleSpinBox
from .inspector import make_editor
from .joints_dialog import safe_filename
from .viewer import WOOD, Viewer3D
from .zero_widget import ZeroWidget

STATE_PATH = Path.home() / ".config" / "rezbar" / "relief.json"
PREVIEW_POINTS = 700_000
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _to_pixmap(a: np.ndarray, max_side: int = 260) -> QPixmap:
    a = np.ascontiguousarray(a)
    if a.ndim == 2:
        img = QImage(a.data, a.shape[1], a.shape[0], a.strides[0], QImage.Format_Grayscale8)
    else:
        img = QImage(a.data, a.shape[1], a.shape[0], a.strides[0], QImage.Format_RGB888)
    return QPixmap.fromImage(img.copy()).scaled(max_side, max_side, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class _Task(QObject):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def start(self, fn):
        def run():
            try:
                self.done.emit(fn(self.progress.emit))
            except Exception as e:  # noqa: BLE001
                self.failed.emit(f"{type(e).__name__}: {e}")

        threading.Thread(target=run, daemon=True).start()


def _resize(a: np.ndarray, w: int, h: int) -> np.ndarray:
    return np.asarray(Image.fromarray(a.astype(np.float32), mode="F").resize((w, h), Image.BILINEAR))


def surface_mesh(surf: hm.ReliefSurface, z: np.ndarray | None = None) -> pv.PolyData:
    """Povrch polotovaru s reliéfem + boky a dno, pro náhled (zředěný na rozumný počet bodů)."""
    z = surf.z if z is None else z
    W, L, T = surf.stock
    i0 = max(0, int(round((0 - surf.x0) / surf.res)))
    j0 = max(0, int(round((0 - surf.y0) / surf.res)))
    i1 = min(z.shape[1] - 1, int(round((W - surf.x0) / surf.res)))
    j1 = min(z.shape[0] - 1, int(round((L - surf.y0) / surf.res)))
    sub = z[j0:j1 + 1, i0:i1 + 1]
    k = max(1, int(np.ceil(np.sqrt(sub.size / PREVIEW_POINTS))))
    sub = sub[::k, ::k]
    xs = surf.x0 + (i0 + np.arange(sub.shape[1]) * k) * surf.res
    ys = surf.y0 + (j0 + np.arange(sub.shape[0]) * k) * surf.res
    gx, gy = np.meshgrid(xs, ys)
    top = pv.StructuredGrid(gx, gy, sub).extract_surface(algorithm=None)
    # boky: po obvodu od povrchu dolů k -T
    rim = np.concatenate([np.column_stack([xs, np.full_like(xs, ys[0]), sub[0]]),
                          np.column_stack([np.full_like(ys[1:], xs[-1]), ys[1:], sub[1:, -1]]),
                          np.column_stack([xs[::-1][1:], np.full(len(xs) - 1, ys[-1]), sub[-1, ::-1][1:]]),
                          np.column_stack([np.full(len(ys) - 2, xs[0]), ys[::-1][1:-1], sub[::-1, 0][1:-1]])])
    n = len(rim)
    bottom = rim.copy()
    bottom[:, 2] = -T
    pts = np.vstack([rim, bottom])
    quads = [[4, i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
    sides = pv.PolyData(pts, np.asarray(quads).ravel())
    base = pv.Box((xs[0], xs[-1], ys[0], ys[-1], -T, -T + 0.01))
    return top.merge(sides).merge(base.extract_surface(algorithm=None))


class ReliefDialog(QWidget):
    def __init__(self, cfg: MachineConfig, parent=None):
        super().__init__(parent, Qt.Window)
        self.cfg = cfg
        self.setWindowTitle("rezbar – reliéf z fotky")
        self.resize(1400, 860)
        st = _load_state()
        self.last_dir = st.get("_last_dir")
        self.photo_path: str | None = st.get("photo")
        self.rgb_full = self.alpha_full = None
        self.rgb = self.alpha = None
        self.mask = None
        self.depth = None
        self.surf: hm.ReliefSurface | None = None
        self.job: rcam.ReliefJob | None = None
        self.sim = None
        self._busy = False
        specs = hm.SHAPE_PARAMS + hm.PLACE_PARAMS + rcam.CAM_PARAMS
        sv = st.get("values", {})
        self.values = {}
        for p in specs:
            try:
                self.values[p.name] = p.coerce(sv.get(p.name, p.default))
            except (ValueError, TypeError):
                self.values[p.name] = p.default

        split = QSplitter()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.addWidget(split)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(470)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        panel = QWidget()
        lay = QVBoxLayout(panel)
        scroll.setWidget(panel)
        split.addWidget(scroll)

        # ---- 1. fotka
        g = QGroupBox("1. Fotka")
        gl = QVBoxLayout(g)
        row = QHBoxLayout()
        b = QPushButton("Otevřít fotku…")
        b.clicked.connect(self.open_photo)
        row.addWidget(b)
        self.photo_lbl = QLabel("—")
        self.photo_lbl.setStyleSheet("color: gray")
        row.addWidget(self.photo_lbl, 1)
        gl.addLayout(row)
        thumbs = QHBoxLayout()
        self.thumb_photo = QLabel()
        self.thumb_depth = QLabel()
        for t in (self.thumb_photo, self.thumb_depth):
            t.setMinimumSize(190, 150)
            t.setAlignment(Qt.AlignCenter)
            t.setStyleSheet("background: #222; color: #888")
            thumbs.addWidget(t)
        self.thumb_photo.setText("přetáhněte sem fotku\n(z Dolphinu, prohlížeče…)\nnebo Ctrl+V")
        self.thumb_depth.setText("mapa hloubky")
        gl.addLayout(thumbs)
        crow = QHBoxLayout()
        crow.addWidget(QLabel("Ořez %:"))
        self.crop_e = []
        c0 = st.get("crop", [0, 0, 0, 0])
        for i, name in enumerate(("vlevo", "vpravo", "nahoře", "dole")):
            e = DoubleSpinBox()
            e.setRange(0, 45)
            e.setDecimals(1)
            e.setValue(float(c0[i]) if i < len(c0) else 0.0)
            e.setToolTip(f"Ořez {name} v procentech")
            e.setKeyboardTracking(False)
            e.valueChanged.connect(lambda _v: self.apply_crop())
            self.crop_e.append(e)
            crow.addWidget(e)
        gl.addLayout(crow)
        lay.addWidget(g)

        # ---- 2. pozadí a hloubka
        g = QGroupBox("2. Pozadí a hloubka")
        f = QFormLayout(g)
        self.seg = QComboBox()
        for k, label in rdepth.SEGMENTERS.items():
            self.seg.addItem(label, k)
        self.seg.setCurrentIndex(max(0, self.seg.findData(st.get("segment", "isnet-general-use"))))
        self.seg.currentIndexChanged.connect(lambda _i: self.update_mask())
        f.addRow("Pozadí", self.seg)
        self.backend = QComboBox()
        for k, bk in rdepth.BACKENDS.items():
            ok, why = bk.available()
            self.backend.addItem(bk.label + ("" if ok else " – nedostupné"), k)
            self.backend.setItemData(self.backend.count() - 1, bk.note + ("" if ok else f"\n{why}"), Qt.ToolTipRole)
        self.backend.setCurrentIndex(max(0, self.backend.findData(st.get("backend", rdepth.DEFAULT_BACKEND))))
        self.backend.currentIndexChanged.connect(lambda _i: self.update_depth())
        f.addRow("Model hloubky", self.backend)
        self.backend_note = QLabel()
        self.backend_note.setWordWrap(True)
        self.backend_note.setStyleSheet("color: gray")
        f.addRow(self.backend_note)
        row = QHBoxLayout()
        self.btn_ai = QPushButton("Spočítat pozadí a hloubku")
        self.btn_ai.setToolTip("AI kroky běží na procesoru; výsledek se uloží, podruhé je hned")
        self.btn_ai.clicked.connect(self.run_ai)
        row.addWidget(self.btn_ai)
        row.addStretch(1)
        f.addRow(row)
        self.ai_status = QLabel()
        self.ai_status.setWordWrap(True)
        f.addRow(self.ai_status)
        lay.addWidget(g)

        # ---- 3. tvar
        self.editors = {}
        g = QGroupBox("3. Tvar reliéfu")
        f = QFormLayout(g)
        for p in hm.SHAPE_PARAMS:
            self._add_editor(f, p)
        lay.addWidget(g)

        # ---- 4. umístění
        g = QGroupBox("4. Polotovar a umístění")
        f = QFormLayout(g)
        for p in hm.PLACE_PARAMS:
            self._add_editor(f, p)
        self.region = QComboBox()
        for k, label in hm.REGION_SHAPES.items():
            self.region.addItem(label, k)
        self.region.setCurrentIndex(max(0, self.region.findData(st.get("region", "ellipse"))))
        self.region.currentIndexChanged.connect(lambda _i: self.schedule())
        f.addRow("Tvar oblasti", self.region)
        center = QPushButton("Doprostřed polotovaru")
        center.clicked.connect(self.center_on_stock)
        f.addRow(center)
        lay.addWidget(g)

        # ---- 5. frézy a dráhy
        g = QGroupBox("5. Frézy a dráhy")
        f = QFormLayout(g)
        self.rough_tool = QComboBox()
        self.finish_tool = QComboBox()
        for t in cfg.tools:
            if t.type == "flat":
                self.rough_tool.addItem(t.name, t.id)
            if t.type in ("ball", "flat"):
                self.finish_tool.addItem(t.name, t.id)
        self.rough_tool.setCurrentIndex(max(0, self.rough_tool.findData(st.get("rough_tool", "T2"))))
        ball = next((t.id for t in cfg.tools if t.type == "ball"), None)
        self.finish_tool.setCurrentIndex(max(0, self.finish_tool.findData(st.get("finish_tool", ball))))
        self.rough_tool.currentIndexChanged.connect(lambda _i: self._cam_changed())
        self.finish_tool.currentIndexChanged.connect(lambda _i: self._cam_changed())
        f.addRow("Hrubovací fréza", self.rough_tool)
        f.addRow("Dokončovací fréza", self.finish_tool)
        for p in rcam.CAM_PARAMS:
            self._add_editor(f, p, cam=True)
        row = QHBoxLayout()
        self.btn_cam = QPushButton("Spočítat dráhy")
        self.btn_cam.clicked.connect(self.run_cam)
        row.addWidget(self.btn_cam)
        row.addStretch(1)
        f.addRow(row)
        lay.addWidget(g)

        # ---- 6. nula
        g = QGroupBox("6. Nula obrobku (nastavuje se ručně na stroji)")
        gl = QVBoxLayout(g)
        zs = st.get("zero") or {}
        try:
            zero = WorkZero(zs.get("xy", "LF"), "top", bool(zs.get("touch", False)))
        except ValueError:
            zero = WorkZero()
        self.zero_w = ZeroWidget(zero, self._touch_tool().diameter, allow_bottom=False,
                                 touch_text="XY hledám dotykem boku frézy na hranu")
        self.zero_w.changed.connect(lambda _z: (self.remember(), self.refresh_view(False)))
        gl.addWidget(self.zero_w)
        note = QLabel("XY se nastaví jednou (první frézou). Po výměně frézy se znovu dotkne jen Z, "
                      "na neobrobené horní ploše mimo oblast reliéfu.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        gl.addWidget(note)
        lay.addWidget(g)

        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        lay.addWidget(self.info)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_save = QPushButton("Uložit G-code…")
        self.btn_save.clicked.connect(self.save)
        row.addWidget(self.btn_save)
        lay.addLayout(row)
        lay.addStretch(1)

        # ---- náhled
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.viewer = Viewer3D()
        rl.addWidget(self.viewer, 1)
        vrow = QHBoxLayout()
        vrow.addWidget(QLabel("Zobrazit:"))
        self.show_mode = QComboBox()
        self.show_mode.addItem("požadovaný povrch", "target")
        self.show_mode.addItem("po frézování (simulace)", "sim")
        self.show_mode.currentIndexChanged.connect(lambda _i: self.refresh_view(False))
        vrow.addWidget(self.show_mode)
        self.show_paths = QComboBox()
        for k, label in (("none", "bez drah"), ("rough", "dráhy hrubování"), ("finish", "dráhy dokončení")):
            self.show_paths.addItem(label, k)
        self.show_paths.currentIndexChanged.connect(lambda _i: self.refresh_view(False))
        vrow.addWidget(self.show_paths)
        self.light = QCheckBox("Boční světlo")
        self.light.setChecked(st.get("light", True))
        self.light.toggled.connect(lambda _v: self.apply_light())
        vrow.addWidget(self.light)
        self.light_az = QSlider(Qt.Horizontal)
        self.light_az.setRange(0, 359)
        self.light_az.setValue(int(st.get("light_az", 135)))
        self.light_az.setToolTip("Odkud světlo svítí")
        self.light_az.valueChanged.connect(lambda _v: self.apply_light())
        vrow.addWidget(self.light_az, 1)
        rl.addLayout(vrow)
        split.addWidget(right)
        split.setStretchFactor(1, 1)

        self.setAcceptDrops(True)
        # 3D náhled by přetažený soubor zkoušel načíst jako síť – fotka má jít kamkoli do okna
        self.viewer.plotter.interactor.setAcceptDrops(False)
        QShortcut(QKeySequence.Paste, self, activated=self.paste_photo)
        self._timer = QTimer(self, singleShot=True, interval=250, timeout=self.rebuild_surface)
        self._update_backend_note()
        QTimer.singleShot(0, self._restore)

    # ------------------------------------------------------------------ pomocné
    def _add_editor(self, form, p, cam=False):
        e = make_editor(p, self.values[p.name], self._set_cam if cam else self._set)
        self.editors[p.name] = e
        form.addRow(p.label, e)

    def _set(self, name, value):
        self.values[name] = value
        self.schedule()

    def _set_cam(self, name, value):
        self.values[name] = value
        self._cam_changed()

    def _cam_changed(self):
        self.job = self.sim = None
        self.zero_w.set_tool_diameter(self._touch_tool().diameter)
        self.remember()
        self.update_info()
        self.refresh_view(False)

    def _touch_tool(self):
        if self.values["hrubovani"] and self.rough_tool.currentData():
            return self.cfg.tool(self.rough_tool.currentData())
        return self.cfg.tool(self.finish_tool.currentData())

    def _backend(self) -> rdepth.DepthBackend:
        return rdepth.BACKENDS[self.backend.currentData()]

    def _update_backend_note(self):
        bk = self._backend()
        ok, why = bk.available()
        self.backend_note.setText(bk.note + ("" if ok else f"<br><span style='color:#d33'>{why}</span>"))

    def _crop(self):
        return tuple(e.value() for e in self.crop_e)

    def schedule(self):
        self.job = self.sim = None
        self.remember()
        self._timer.start()

    def remember(self):
        z = self.zero_w.value() if hasattr(self, "zero_w") else WorkZero()
        st = {"values": self.values, "photo": self.photo_path, "crop": list(self._crop()),
              "segment": self.seg.currentData(), "backend": self.backend.currentData(),
              "region": self.region.currentData() if hasattr(self, "region") else "ellipse",
              "rough_tool": self.rough_tool.currentData() if hasattr(self, "rough_tool") else None,
              "finish_tool": self.finish_tool.currentData() if hasattr(self, "finish_tool") else None,
              "zero": {"xy": z.xy, "touch": z.touch},
              "light": self.light.isChecked() if hasattr(self, "light") else True,
              "light_az": self.light_az.value() if hasattr(self, "light_az") else 135,
              "_last_dir": self.last_dir}
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _restore(self):
        if self.photo_path and Path(self.photo_path).exists():
            self.load_photo(self.photo_path)
        else:
            self.update_info()
            self.viewer.show_job([], None, reset_view=True)

    # ------------------------------------------------------------------ fotka, maska, hloubka
    def open_photo(self):
        start = self.last_dir or str(Path.home())
        fn, _ = QFileDialog.getOpenFileName(self, "Fotka nebo mapa hloubky", start,
                                            "Obrázky (*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff)")
        if fn:
            self.last_dir = str(Path(fn).parent)
            self.load_photo(fn)

    # přetažení z Dolphinu / prohlížeče a vložení ze schránky
    @staticmethod
    def _photo_from_mime(mime) -> tuple[str | None, str]:
        """(cesta k obrázku, chyba). Obrázek bez souboru (z prohlížeče) se uloží do cache."""
        for url in mime.urls() if mime.hasUrls() else []:
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.suffix.lower() in IMAGE_EXT and p.is_file():
                    return str(p), ""
                return None, f"{p.name} není podporovaný obrázek ({', '.join(sorted(IMAGE_EXT))})."
        if mime.hasImage():
            img = mime.imageData()
            if isinstance(img, QImage) and not img.isNull():
                rdepth.CACHE_DIR.mkdir(parents=True, exist_ok=True)
                out = rdepth.CACHE_DIR / f"vlozeno-{time.strftime('%Y%m%d-%H%M%S')}.png"
                img.save(str(out))
                return str(out), ""
        if mime.hasUrls():
            return None, "Obrázek z internetu nejde vzít přímo – uložte ho nebo ho přetáhněte jako obrázek."
        return None, "Ve schránce / přetažených datech není obrázek."

    def dragEnterEvent(self, e):
        m = e.mimeData()
        if m.hasImage() or any(u.isLocalFile() for u in (m.urls() if m.hasUrls() else [])):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        e.acceptProposedAction()

    def dropEvent(self, e):
        path, err = self._photo_from_mime(e.mimeData())
        if path:
            e.acceptProposedAction()
            self.load_photo(path)
        else:
            QMessageBox.warning(self, "Přetažení", err)

    def paste_photo(self):
        path, err = self._photo_from_mime(QApplication.clipboard().mimeData())
        if path:
            self.load_photo(path)
        else:
            self.ai_status.setText(f"<span style='color:#b08000'>⚠ {err}</span>")

    def load_photo(self, fn):
        try:
            self.rgb_full, self.alpha_full = rdepth.load_photo(fn)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Fotku nelze otevřít", str(e))
            return
        self.photo_path = fn
        self.last_dir = self.last_dir or str(Path(fn).parent)
        h, w = self.rgb_full.shape[:2]
        self.photo_lbl.setText(f"{Path(fn).name} ({w}×{h})")
        self.apply_crop(reset_view=True)

    def apply_crop(self, reset_view=False):
        if self.rgb_full is None:
            return
        self.rgb, self.alpha = rdepth.crop(self.rgb_full, self.alpha_full, self._crop())
        self.mask = self.depth = None
        self.update_mask(quiet=True)
        self.update_depth(reset_view=reset_view)

    def _mask_key(self):
        return f"mask|{self.seg.currentData()}"

    def _depth_key(self):
        return f"depth|{self.backend.currentData()}"

    def update_mask(self, quiet=False):
        if self.rgb is None:
            return
        kind = self.seg.currentData()
        if kind in ("none", "ellipse", "alpha"):
            if kind == "alpha" and self.alpha is None:
                self.ai_status.setText("<span style='color:#b08000'>Fotka nemá průhlednost – použije se celá.</span>")
            self.mask = rdepth.segment(self.rgb, self.alpha, kind, lambda s: None)
        elif rdepth.has_cached(self.rgb, self._mask_key()):
            self.mask = rdepth.cached(self.rgb, self._mask_key(), lambda: None)
        else:
            self.mask = None
        self._thumbs()
        if not quiet:
            self.remember()
            self.schedule()

    def update_depth(self, reset_view=False):
        self._update_backend_note()
        if self.rgb is None:
            return
        bk = self._backend()
        if bk.key == "image":
            self.depth = bk.estimate(self.rgb, lambda s: None)
        elif rdepth.has_cached(self.rgb, self._depth_key()):
            self.depth = rdepth.cached(self.rgb, self._depth_key(), lambda: None)
        else:
            self.depth = None
        self._thumbs()
        self.remember()
        self.schedule()
        if reset_view:
            self._reset_next = True

    def run_ai(self):
        if self.rgb is None or self._busy:
            return
        bk = self._backend()
        ok, why = bk.available()
        if not ok:
            QMessageBox.warning(self, "Model není k dispozici", why)
            return
        rgb, alpha, seg = self.rgb, self.alpha, self.seg.currentData()
        mkey, dkey = self._mask_key(), self._depth_key()
        need_mask = self.mask is None
        need_depth = self.depth is None

        def work(progress):
            t0 = time.time()
            m = d = None
            if need_mask:
                m = rdepth.cached(rgb, mkey, lambda: rdepth.segment(rgb, alpha, seg, progress))
            if need_depth:
                d = rdepth.cached(rgb, dkey, lambda: bk.estimate(rgb, progress))
            return rgb, m, d, time.time() - t0

        if not need_mask and not need_depth:
            self.ai_status.setText("Pozadí i hloubka už jsou spočítané.")
            return
        self._start(work, self._ai_done, self.btn_ai, "AI")

    def _ai_done(self, res):
        rgb, m, d, dt = res
        if rgb is not self.rgb:
            return  # mezitím jiná fotka / ořez
        if m is not None:
            self.mask = m
        if d is not None:
            self.depth = d
        self.ai_status.setText(f"Hotovo za {dt:.0f} s.")
        self._thumbs()
        self.schedule()

    def _start(self, fn, on_done, button, what):
        self._busy = True
        button.setEnabled(False)
        task = _Task(self)
        self._task = task
        t0 = time.time()
        task.progress.connect(lambda s: self.ai_status.setText(f"{what}: {s}"))

        def finish(ok, payload):
            self._busy = False
            button.setEnabled(True)
            QApplication.restoreOverrideCursor()
            if ok:
                on_done(payload)
            else:
                self.ai_status.setText(f"<span style='color:#d33'>✖ {what}: {payload}</span>")

        task.done.connect(lambda r: finish(True, r))
        task.failed.connect(lambda e: finish(False, e))
        QApplication.setOverrideCursor(Qt.BusyCursor)
        self.ai_status.setText(f"{what}: běží… (start {time.strftime('%H:%M:%S', time.localtime(t0))})")
        task.start(fn)

    def _thumbs(self):
        if self.rgb is None:
            return
        img = self.rgb.astype(np.float32)
        if self.mask is not None:
            m = self.mask[..., None]
            img = img * (0.35 + 0.65 * m) + np.array([40, 0, 0]) * (1 - m)
        self.thumb_photo.setPixmap(_to_pixmap(np.clip(img, 0, 255).astype(np.uint8)))
        if self.depth is not None:
            d = self.depth
            lo, hi = np.percentile(d, [1, 99.5])
            g = np.clip((d - lo) / max(hi - lo, 1e-9) * 255, 0, 255).astype(np.uint8)
            self.thumb_depth.setPixmap(_to_pixmap(g))
        else:
            self.thumb_depth.clear()
            self.thumb_depth.setText("mapa hloubky\n– spusťte „Spočítat“ –")

    # ------------------------------------------------------------------ povrch a náhled
    def center_on_stock(self):
        for k, v in (("stred_x", self.values["stock_w"] / 2), ("stred_y", self.values["stock_l"] / 2)):
            self.values[k] = v
            e = self.editors[k]
            e.blockSignals(True)
            e.setValue(v)
            e.blockSignals(False)
        self.schedule()

    def rebuild_surface(self):
        self.surf = None
        if self.depth is None:
            self.update_info()
            self.refresh_view(getattr(self, "_reset_next", False))
            return
        p = self.values
        d = self.depth
        m = self.mask if self.mask is not None else np.ones(d.shape, np.float32)
        # pracovní rozlišení ~ rozlišení mřížky (víc detailu fréza neudělá)
        h, w = d.shape
        tw = int(min(w, max(64, p["sirka"] / p["rozliseni"])))
        th = max(2, int(round(tw * h / w)))
        if tw < w:
            d = _resize(d, tw, th)
            m = _resize(m, tw, th)
        try:
            h01 = hm.shape_relief(d, m, p["sirka"] / d.shape[1], p)
            margin = max(t.radius for t in self.cfg.tools) + 2.0
            self.surf = hm.place(h01, p, self.region.currentData(), margin)
        except Exception as e:  # noqa: BLE001
            self.info.setText(f"<span style='color:#d33'>✖ {e}</span>")
            return
        self.update_info()
        self.refresh_view(getattr(self, "_reset_next", False))
        self._reset_next = False

    def _zero_xyz(self):
        if self.surf is None:
            return (0.0, 0.0, 0.0)
        return zero_point(self.surf.bbox(), self.zero_w.value(), self._touch_tool().radius)

    def refresh_view(self, reset_view=False):
        if self.surf is None:
            self.viewer.show_job([], None, reset_view=reset_view)
            return
        z = self.sim if (self.show_mode.currentData() == "sim" and self.sim is not None) else None
        mesh = surface_mesh(self.surf, z)
        lines = None
        if self.job is not None:
            which = self.show_paths.currentData()
            tp = self.job.rough if which == "rough" else self.job.finish if which == "finish" else None
            if tp is not None:
                lines = toolpath_polylines(tp, step=2.0)
        self.viewer.show_job([(mesh, WOOD, 1.0)], lines, reset_view=reset_view, zero=self._zero_xyz())
        self.apply_light()

    def apply_light(self):
        self.viewer.set_side_light(self.light.isChecked(), self.light_az.value(), 18.0)
        self.remember()

    # ------------------------------------------------------------------ dráhy a G-code
    def run_cam(self):
        if self.surf is None or self._busy:
            return
        surf = self.surf
        p = dict(self.values)
        rt = self.cfg.tool(self.rough_tool.currentData()) if self.rough_tool.currentData() else None
        ft = self.cfg.tool(self.finish_tool.currentData())

        def work(progress):
            progress("počítám dráhy…")
            job = rcam.plan(surf, rt, ft, p, self.cfg)
            progress("simuluji povrch po frézování…")
            sim = rcam.machined_surface(job.tip_finish, surf.res, ft)
            return surf, job, sim

        self._start(work, self._cam_done, self.btn_cam, "Dráhy")

    def _cam_done(self, res):
        surf, job, sim = res
        if surf is not self.surf:
            return
        self.job, self.sim = job, sim
        self.ai_status.setText("Dráhy spočítané.")
        if self.show_mode.currentData() != "sim":
            self.show_mode.setCurrentIndex(self.show_mode.findData("sim"))
        else:
            self.refresh_view(False)
        self.update_info()

    def update_info(self):
        lines = []
        if self.rgb is None:
            lines.append("Otevřete fotku (nebo hotovou mapu hloubky – pak model „Bez AI“).")
        elif self.depth is None:
            lines.append("Mapa hloubky ještě není – klikněte na <b>Spočítat pozadí a hloubku</b>.")
        if self.surf is not None:
            rw, rh = self.surf.relief_size
            lines.append(f"Reliéf {rw:.0f} × {rh:.0f} mm, výška {self.surf.depth:g} mm, mřížka {self.surf.res:g} mm")
            lines += [f"<span style='color:#b08000'>⚠ {w}</span>" for w in self.surf.warnings]
        if self.job is not None:
            j = self.job
            if j.rough is not None:
                lines.append(f"Hrubování {j.rough.tool.name}: {format_time(estimate_time(j.rough, self.cfg))}")
            lines.append(f"Dokončení {j.finish.tool.name}: {format_time(estimate_time(j.finish, self.cfg))}, "
                         f"hřebínek {j.scallop * 1000:.0f} µm")
            lines += [f"<span style='color:#b08000'>⚠ {w}</span>" for w in j.warnings if w not in self.surf.warnings]
        elif self.surf is not None:
            lines.append("Dráhy nejsou spočítané – <b>Spočítat dráhy</b>.")
        self.info.setText("<br>".join(lines))

    def save(self):
        if self.job is None:
            QMessageBox.information(self, "Uložit G-code", "Nejdřív spočítejte dráhy.")
            return
        name = safe_filename(Path(self.photo_path).stem if self.photo_path else "relief")
        start = str(Path(self.last_dir or Path.home()) / f"{name}.ngc")
        fn, _ = QFileDialog.getSaveFileName(self, "Uložit G-code (vzniknou 1–2 soubory)", start, "LinuxCNC (*.ngc)")
        if not fn:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            written, problems = self._write(Path(fn))
        finally:
            QApplication.restoreOverrideCursor()
        if problems:
            QMessageBox.warning(self, "Kontrola G-code", "\n".join(problems[:20]))
        if written:
            QMessageBox.information(self, "Uloženo", f"Uloženo do {Path(fn).parent}:\n" + "\n".join(written))

    def _write(self, p: Path):
        zero = self.zero_w.value()
        zp = self._zero_xyz()
        touch = self._touch_tool()
        note = describe(zero, touch.diameter).replace("horní plocha", "horní plocha polotovaru")
        rw, rh = self.surf.relief_size
        common = [f"reliéf {rw:.0f}×{rh:.0f} mm, výška {self.surf.depth:g} mm, "
                  f"polotovar {self.values['stock_w']:g}×{self.values['stock_l']:g}×{self.values['stock_t']:g} mm",
                  f"střed reliéfu X{self.values['stred_x']:g} Y{self.values['stred_y']:g} od levého předního rohu"]
        progs = []
        if self.job.rough is not None:
            progs.append(("_1_hrubovani", self.job.rough, "1/2 hrubování",
                          [f"pak program 2 ({self.job.finish.tool.name}) – po výměně frézy znovu jen Z"]))
            progs.append(("_2_dokonceni", self.job.finish, "2/2 dokončení",
                          ["XY nula zůstává z programu 1, Z znovu dotknout na neobrobené horní ploše"]))
        else:
            progs.append(("", self.job.finish, "dokončení", []))
        stem = p.stem
        for suf in ("_1_hrubovani", "_2_dokonceni"):
            if stem.endswith(suf):
                stem = stem[: -len(suf)]
        written, problems = [], []
        title = Path(self.photo_path).stem if self.photo_path else "reliéf"
        for suf, tp, what, extra in progs:
            text = to_gcode(shift_toolpath(tp, zp), self.cfg, f"{title} – reliéf {what}",
                            notes=common + extra, zero_note=note)
            rep = check_gcode(text, self.cfg, check_axes=True)
            if not rep.ok:
                problems += [f"{what}: {e}" for e in rep.errors]
                continue
            out = p.with_name(f"{stem}{suf}.ngc")
            out.write_text(text, encoding="utf-8")
            written.append(f"{out.name} ({format_time(estimate_time(tp, self.cfg))})")
        self.last_dir = str(p.parent)
        self.remember()
        return written, problems

    def closeEvent(self, e):
        self.remember()
        self.viewer.close()
        super().closeEvent(e)
