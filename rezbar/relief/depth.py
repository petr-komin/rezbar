"""Odhad hloubky z fotky a odstranění pozadí – vyměnitelné části (backendy).

Každý backend vrací mapu hloubky stejné velikosti jako fotka, větší hodnota =
blíž k divákovi. Výsledky AI se ukládají do ~/.cache/rezbar/relief, takže se
pomalý model nepočítá dvakrát pro stejnou fotku a nastavení.

Lokální modely se stáhnou při prvním použití z Hugging Face:
- Depth Anything V2 (Small / Base / Large) – rychlý, Large je nejpřesnější;
  Base a Large mají nekomerční licenci (CC BY-NC 4.0), Small Apache 2.0;
- Marigold (difuzní model) – pomalejší, jemnější detail; licence OpenRAIL++.
Vzdálené služby se dají doplnit dalším backendem se stejným rozhraním.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

CACHE_DIR = Path(os.environ.get("REZBAR_CACHE", Path.home() / ".cache" / "rezbar" / "relief"))
PATHS_FILE = Path.home() / ".config" / "rezbar" / "paths.json"


def model_dir() -> Path | None:
    """Kam se stahují AI modely: proměnná REZBAR_MODELS, jinak "models" v ~/.config/rezbar/paths.json.

    None = výchozí místa knihoven (~/.cache/huggingface, ~/.u2net).
    """
    v = os.environ.get("REZBAR_MODELS")
    if not v:
        try:
            import json

            v = json.loads(PATHS_FILE.read_text(encoding="utf-8")).get("models")
        except (OSError, ValueError, AttributeError):
            v = None
    return Path(v).expanduser() if v else None


def _hf_cache() -> str | None:
    d = model_dir()
    if d is None:
        return None
    (d / "huggingface").mkdir(parents=True, exist_ok=True)
    return str(d / "huggingface")


def _use_model_dir() -> None:
    """Nasměruje stahování modelů (Hugging Face, rembg) do model_dir(), pokud je nastavený."""
    d = model_dir()
    if d is None:
        return
    (d / "u2net").mkdir(parents=True, exist_ok=True)
    os.environ["U2NET_HOME"] = str(d / "u2net")
    os.environ.setdefault("HF_HUB_CACHE", str(d / "huggingface"))

Progress = Callable[[str], None]


def _torch_threads():
    _use_model_dir()
    import torch

    torch.set_num_threads(max(1, (os.cpu_count() or 2) - 1))
    return torch


@dataclass
class DepthBackend:
    key: str
    label: str
    note: str
    needs: tuple[str, ...] = ()

    def available(self) -> tuple[bool, str]:
        import importlib.util

        missing = [m for m in self.needs if importlib.util.find_spec(m) is None]
        if missing:
            return False, "chybí balíčky: " + ", ".join(missing) + " (pip install -e '.[ai]')"
        return True, ""

    def estimate(self, rgb: np.ndarray, progress: Progress) -> np.ndarray:
        raise NotImplementedError


class ImageBackend(DepthBackend):
    """Bez AI: světlé = vysoko. Pro hotové mapy hloubky nebo kresby."""

    def estimate(self, rgb, progress):
        from .heightmap import luminance

        return luminance(rgb)


class DepthAnythingBackend(DepthBackend):
    def __init__(self, size: str, label: str, note: str):
        super().__init__(f"da2-{size.lower()}", label, note, ("torch", "transformers"))
        self.model_id = f"depth-anything/Depth-Anything-V2-{size}-hf"

    def estimate(self, rgb, progress):
        from PIL import Image

        torch = _torch_threads()
        from transformers import AutoImageProcessor, AutoModelForDepthEstimation

        progress(f"načítám model {self.model_id} (poprvé se stahuje)…")
        cache = _hf_cache()
        proc = AutoImageProcessor.from_pretrained(self.model_id, cache_dir=cache)
        model = AutoModelForDepthEstimation.from_pretrained(self.model_id, cache_dir=cache).eval()
        img = Image.fromarray(rgb)
        progress("počítám hloubku…")
        with torch.inference_mode():
            inputs = proc(images=img, return_tensors="pt")
            out = model(**inputs).predicted_depth  # relativní převrácená hloubka: větší = blíž
            out = torch.nn.functional.interpolate(out[:, None], size=rgb.shape[:2], mode="bicubic",
                                                  align_corners=False)[0, 0]
        return out.numpy().astype(np.float32)


class MarigoldBackend(DepthBackend):
    def __init__(self):
        super().__init__("marigold", "Marigold (pomalý, jemný detail)",
                         "Difuzní model, na procesoru kolem 6 minut. Průměruje několik odhadů.",
                         ("torch", "diffusers", "transformers"))
        self.model_id = "prs-eth/marigold-depth-v1-1"
        self.ensemble = 5
        self.steps = 4
        self.resolution = 768

    def estimate(self, rgb, progress):
        from PIL import Image

        torch = _torch_threads()
        import diffusers

        progress(f"načítám model {self.model_id} (poprvé se stahuje)…")
        # váhy fp16 (2,6 GB místo 5,2 GB), počítá se ve float32 – procesor fp16 neumí rychle
        pipe = diffusers.MarigoldDepthPipeline.from_pretrained(self.model_id, variant="fp16",
                                                               torch_dtype=torch.float32, cache_dir=_hf_cache())
        pipe.set_progress_bar_config(disable=True)
        progress(f"počítám hloubku ({self.ensemble} odhadů × {self.steps} kroků)…")
        with torch.inference_mode():
            out = pipe(Image.fromarray(rgb), num_inference_steps=self.steps, ensemble_size=self.ensemble,
                       processing_resolution=self.resolution, match_input_resolution=True,
                       generator=torch.Generator().manual_seed(0))
        d = np.asarray(out.prediction, dtype=np.float32).squeeze()
        return (1.0 - d).astype(np.float32)  # Marigold: 0 = blízko, 1 = daleko


BACKENDS: dict[str, DepthBackend] = {b.key: b for b in [
    DepthAnythingBackend("Large", "Depth Anything V2 Large (přesný)",
                         "Na procesoru 1–2 minuty. Licence jen pro nekomerční použití."),
    MarigoldBackend(),
    DepthAnythingBackend("Base", "Depth Anything V2 Base", "Rychlejší, méně detailu. Nekomerční licence."),
    DepthAnythingBackend("Small", "Depth Anything V2 Small (rychlý)", "Pár sekund. Licence Apache 2.0."),
    ImageBackend("image", "Bez AI – jas obrázku = výška", "Pro hotové mapy hloubky a kresby."),
]}
DEFAULT_BACKEND = "da2-large"


# ------------------------------------------------------------------ pozadí
SEGMENTERS = {
    "none": "Celý obrázek (bez odstranění pozadí)",
    "alpha": "Průhlednost z PNG",
    "isnet-general-use": "AI – IS-Net (rychlé)",
    "birefnet-general": "AI – BiRefNet (přesné, pomalé)",
    "ellipse": "Elipsa uprostřed",
}


def segment(rgb: np.ndarray, alpha: np.ndarray | None, kind: str, progress: Progress) -> np.ndarray:
    """Maska motivu 0…1 stejné velikosti jako fotka."""
    h, w = rgb.shape[:2]
    if kind == "alpha" and alpha is not None:
        return (alpha.astype(np.float32) / 255.0)
    if kind == "ellipse":
        yy, xx = np.mgrid[0:h, 0:w]
        return ((((xx + 0.5) / w - 0.5) / 0.5) ** 2 + (((yy + 0.5) / h - 0.5) / 0.5) ** 2 <= 1.0).astype(np.float32)
    if kind in ("isnet-general-use", "birefnet-general"):
        from PIL import Image
        _use_model_dir()
        from rembg import new_session, remove

        progress(f"odstraňuji pozadí ({kind}, poprvé se stahuje model)…")
        sess = new_session(kind)
        m = remove(Image.fromarray(rgb), session=sess, only_mask=True)
        return np.asarray(m, dtype=np.float32) / 255.0
    return np.ones((h, w), np.float32)


# ------------------------------------------------------------------ cache
def _key(rgb: np.ndarray, what: str) -> str:
    hsh = hashlib.sha1(rgb.tobytes())
    hsh.update(f"{rgb.shape}|{what}".encode())
    return hsh.hexdigest()


def cached(rgb: np.ndarray, what: str, compute: Callable[[], np.ndarray]) -> np.ndarray:
    p = CACHE_DIR / f"{_key(rgb, what)}.npy"
    if p.exists():
        try:
            return np.load(p)
        except (OSError, ValueError):
            pass
    a = compute()
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.save(p, a)
    except OSError:
        pass
    return a


def has_cached(rgb: np.ndarray, what: str) -> bool:
    return (CACHE_DIR / f"{_key(rgb, what)}.npy").exists()


def load_photo(path, max_side: int = 1600) -> tuple[np.ndarray, np.ndarray | None]:
    """(RGB uint8, alfa nebo None); větší fotky se zmenší, víc detailu fréza stejně neudělá."""
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(Image.open(path))
    img.thumbnail((max_side, max_side), Image.LANCZOS)
    alpha = None
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        alpha = np.asarray(img)[..., 3].copy()
    rgb = np.asarray(img.convert("RGB")).copy()
    return rgb, alpha


def crop(rgb: np.ndarray, alpha, c: tuple[float, float, float, float]):
    """Ořez v procentech (vlevo, vpravo, nahoře, dole)."""
    h, w = rgb.shape[:2]
    l, r, t, b = c
    x0, x1 = int(w * l / 100), max(int(w * l / 100) + 2, int(w * (1 - r / 100)))
    y0, y1 = int(h * t / 100), max(int(h * t / 100) + 2, int(h * (1 - b / 100)))
    return rgb[y0:y1, x0:x1].copy(), (None if alpha is None else alpha[y0:y1, x0:x1].copy())
