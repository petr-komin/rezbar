"""Mapa hloubky → reliéf v milimetrech, umístěný na polotovar.

Souřadnice jako všude v rezbaru: polotovar leží od (0, 0) (levý přední roh) do
(šířka, délka), Z0 = horní plocha, materiál jde do -tloušťky. Reliéf se frézuje
dolů: nejvyšší místo motivu zůstane na horní ploše, pozadí oblasti leží o
„výšku reliéfu“ níž, okolí oblasti zůstává nedotčené (rámeček).

Mapa hloubky je 2D pole, větší hodnota = blíž k divákovi = výš. Vzniká z fotky
(AI odhad hloubky) nebo se načte přímo jako šedotónový obrázek. Je nezávislá
na tvaru polotovaru (pozdější obtočení kolem válce pro 4. osu).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from ..model.features import ParamSpec

MAX_CELLS = 3_000_000  # strop velikosti mřížky (paměť a rychlost)

# ------------------------------------------------------------------ parametry
SHAPE_PARAMS = [
    ParamSpec("vyska", "Výška reliéfu", "float", 6.0, 0.2, 60, "mm",
              "Rozdíl mezi nejvyšším místem motivu a pozadím; o tolik se pozadí sníží pod horní plochu"),
    ParamSpec("zplosteni", "Zploštění", "float", 0.6, 0.0, 0.95, "",
              "Stlačí velké skoky hloubky (obrys proti pozadí, hloubka scény), jemný tvar nechá – "
              "typický basreliéf 0,5–0,8; 0 = hloubka jak z modelu"),
    ParamSpec("detail", "Detail", "float", 1.5, 0.0, 6.0, "×",
              "Jemné tvary do ~1 mm (srst, oči, záhyby): 1 = jak z modelu, víc = zvýrazní, 0 = potlačí"),
    ParamSpec("kontrast", "Kontrast (gama)", "float", 1.0, 0.2, 4.0, "",
              "Pod 1 zvedá nízká místa, nad 1 je stlačí"),
    ParamSpec("vyhlazeni", "Vyhlazení", "float", 0.3, 0.0, 10.0, "mm", "Rozmazání šumu z modelu"),
    ParamSpec("nabeh", "Náběh k okraji", "float", 3.0, 0.0, 50.0, "mm",
              "Na této šířce u okraje motivu klesne reliéf plynule do roviny pozadí"),
    ParamSpec("invert", "Obrátit hloubku", "bool", False, help="Když vyjde reliéf naruby (vzadu nahoře)"),
]

PLACE_PARAMS = [
    ParamSpec("stock_w", "Polotovar – šířka X", "float", 160.0, 5, 2000, "mm"),
    ParamSpec("stock_l", "Polotovar – délka Y", "float", 160.0, 5, 2000, "mm"),
    ParamSpec("stock_t", "Polotovar – tloušťka", "float", 20.0, 1, 300, "mm"),
    ParamSpec("sirka", "Šířka reliéfu", "float", 120.0, 2, 2000, "mm", "Výška obrázku se dopočítá z poměru stran"),
    ParamSpec("stred_x", "Střed X", "float", 80.0, -2000, 4000, "mm", "Od levé hrany polotovaru"),
    ParamSpec("stred_y", "Střed Y", "float", 80.0, -2000, 4000, "mm", "Od přední hrany polotovaru"),
    ParamSpec("natoceni", "Natočení", "float", 0.0, -360, 360, "°", "Proti směru hodinových ručiček"),
    ParamSpec("okraj", "Okraj oblasti", "float", 4.0, 0.0, 200, "mm",
              "Kolik pozadí zůstane kolem motivu uvnitř vyfrézované oblasti"),
    ParamSpec("rozliseni", "Rozlišení mřížky", "float", 0.2, 0.05, 2.0, "mm",
              "Rozestup bodů povrchu; menší = jemnější, ale pomalejší"),
]
REGION_SHAPES = {"rect": "obdélník", "ellipse": "elipsa"}


# ------------------------------------------------------------------ zpracování mapy
def luminance(rgb: np.ndarray) -> np.ndarray:
    a = rgb.astype(np.float32)
    if a.ndim == 2:
        return a / 255.0
    return (0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]) / 255.0


def _normalize(d: np.ndarray, mask: np.ndarray) -> np.ndarray:
    vals = d[mask] if mask.any() else d.ravel()
    lo, hi = np.percentile(vals, [1.0, 99.5])
    if hi - lo < 1e-9:
        return np.zeros_like(d, dtype=np.float32)
    return np.clip((d - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


def _smoothstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _poisson(div: np.ndarray) -> np.ndarray:
    """Řeší Δh = div s Neumannovou okrajovou podmínkou (DCT)."""
    from scipy.fft import dctn, idctn

    ny, nx = div.shape
    F = dctn(div, type=2, norm="ortho")
    wy = 2.0 * np.cos(np.pi * np.arange(ny) / ny) - 2.0
    wx = 2.0 * np.cos(np.pi * np.arange(nx) / nx) - 2.0
    den = wy[:, None] + wx[None, :]
    den[0, 0] = 1.0
    F = F / den
    F[0, 0] = 0.0
    return idctn(F, type=2, norm="ortho")


def compress_gradients(d: np.ndarray, amount: float, mask: np.ndarray | None = None) -> np.ndarray:
    """Basreliéf v gradientové oblasti (podle Weyrich a kol. 2007, zjednodušeně).

    Sklony se vztáhnou k typickému sklonu motivu a velké (skoky na obrysu, hloubka
    scény) se logaritmicky stlačí; povrch se pak složí zpět řešením Poissonovy
    rovnice. Obrys a jemný tvar zůstanou čitelné i při malé výšce reliéfu.
    amount 0 = beze změny, 0,95 = velmi ploché. S maskou se sklony mimo motiv a přes
    jeho okraj vynulují – motiv „plave“, okraj pak řeší náběh do roviny.
    """
    if amount <= 1e-6 and mask is None:
        return d
    gx = np.diff(d, axis=1, append=d[:, -1:])
    gy = np.diff(d, axis=0, append=d[-1:, :])
    if mask is not None:
        mx = mask & np.concatenate([mask[:, 1:], mask[:, -1:]], axis=1)
        my = mask & np.concatenate([mask[1:, :], mask[-1:, :]], axis=0)
        gx = np.where(mx, gx, 0.0)
        gy = np.where(my, gy, 0.0)
    mag = np.hypot(gx, gy)
    nz = mag[mag > 1e-9]
    if not len(nz):
        return d
    ref = float(np.median(nz))  # typický sklon
    if amount > 1e-6:
        k = 0.25 * amount / (1.0 - amount)
        scale = np.log1p(k * mag / ref) / (k * np.maximum(mag / ref, 1e-12))
        gx, gy = gx * scale, gy * scale
    div = gx - np.concatenate([np.zeros_like(gx[:, :1]), gx[:, :-1]], axis=1)
    div += gy - np.concatenate([np.zeros_like(gy[:1, :]), gy[:-1, :]], axis=0)
    return _poisson(div.astype(np.float64)).astype(np.float32)


def shape_relief(depth: np.ndarray, mask: np.ndarray | None, px_mm: float, p: dict) -> np.ndarray:
    """Tvar reliéfu 0…1 (1 = nejvyšší místo) v rozlišení mapy. px_mm = velikost pixelu v mm."""
    d = np.asarray(depth, dtype=np.float32)
    if mask is None:
        m = np.ones(d.shape, bool)
    else:  # lehké rozmazání proti zubatému okraji masky
        m = ndimage.gaussian_filter(np.asarray(mask, dtype=np.float32), 1.0) > 0.5
    if p["invert"]:
        d = -d
    d = _normalize(d, m)
    # basreliéf: stlačí se velké skoky hloubky (obrys proti pozadí), jemný tvar zůstane;
    # pozadí za maskou se do tvaru nepromítne
    h = compress_gradients(d, p["zplosteni"], None if m.all() else m)
    if abs(p["detail"] - 1.0) > 1e-6:
        sigma = max(1.0, 1.0 / px_mm)  # jemný detail ~ do 1 mm
        h = h + (p["detail"] - 1.0) * (h - ndimage.gaussian_filter(h, sigma))
    if p["vyhlazeni"] > 0:
        h = ndimage.gaussian_filter(h, p["vyhlazeni"] / px_mm)
    h = _normalize(h, m)
    if abs(p["kontrast"] - 1.0) > 1e-6:
        h = h ** p["kontrast"]
    # náběh do roviny u okraje motivu i u okraje obrázku
    if p["nabeh"] > 0:
        padded = np.pad(m, 1, constant_values=False)
        dist = ndimage.distance_transform_edt(padded)[1:-1, 1:-1] * px_mm
        fade = _smoothstep(dist / p["nabeh"])
        h = h * ndimage.gaussian_filter(fade, max(0.5, 0.3 / px_mm)) * (dist > 0)
    else:
        h = h * m
    return h.astype(np.float32)


# ------------------------------------------------------------------ umístění na polotovar
@dataclass
class ReliefSurface:
    z: np.ndarray  # [iy, ix] výška povrchu v mm (0 = horní plocha, záporné = pod ní)
    x0: float
    y0: float
    res: float
    region: np.ndarray  # bool – buňky uvnitř frézované oblasti
    stock: tuple[float, float, float]  # šířka, délka, tloušťka
    relief_size: tuple[float, float]
    depth: float  # výška reliéfu (hloubka pozadí)
    warnings: list[str]

    @property
    def shape(self):
        return self.z.shape

    def xs(self) -> np.ndarray:
        return self.x0 + np.arange(self.z.shape[1]) * self.res

    def ys(self) -> np.ndarray:
        return self.y0 + np.arange(self.z.shape[0]) * self.res

    def region_bounds(self) -> tuple[float, float, float, float]:
        iy, ix = np.nonzero(self.region)
        if not len(ix):
            return (0.0, 0.0, 0.0, 0.0)
        return (self.x0 + ix.min() * self.res, self.x0 + ix.max() * self.res,
                self.y0 + iy.min() * self.res, self.y0 + iy.max() * self.res)

    def bbox(self):
        w, l, t = self.stock
        return (0.0, w, 0.0, l, -t, 0.0)


def place(height01: np.ndarray, p: dict, region_shape: str = "rect", margin_mm: float = 4.0) -> ReliefSurface:
    """Umístí tvar 0…1 na polotovar. margin_mm = rezerva mřížky kolem oblasti (aspoň poloměr frézy)."""
    hh, ww = height01.shape
    rw = p["sirka"]
    rh = rw * hh / ww
    vyska = p["vyska"]
    ok = p["okraj"]
    ang = math.radians(p["natoceni"])
    ca, sa = math.cos(ang), math.sin(ang)
    hx, hy = rw / 2 + ok, rh / 2 + ok  # poloosy oblasti
    # obalový obdélník oblasti po natočení
    ex = abs(hx * ca) + abs(hy * sa)
    ey = abs(hx * sa) + abs(hy * ca)
    cx, cy = p["stred_x"], p["stred_y"]
    W, L, T = p["stock_w"], p["stock_l"], p["stock_t"]
    x0 = min(0.0, cx - ex) - margin_mm
    x1 = max(W, cx + ex) + margin_mm
    y0 = min(0.0, cy - ey) - margin_mm
    y1 = max(L, cy + ey) + margin_mm
    res = p["rozliseni"]
    warnings = []
    cells = (x1 - x0) / res * (y1 - y0) / res
    if cells > MAX_CELLS:
        res = math.sqrt((x1 - x0) * (y1 - y0) / MAX_CELLS)
        res = math.ceil(res * 100) / 100
        warnings.append(f"Rozlišení mřížky zvětšeno na {res:g} mm (polotovar je velký).")
    nx = int(math.ceil((x1 - x0) / res)) + 1
    ny = int(math.ceil((y1 - y0) / res)) + 1
    X = x0 + np.arange(nx, dtype=np.float32) * res
    Y = y0 + np.arange(ny, dtype=np.float32) * res
    gx, gy = np.meshgrid(X - cx, Y - cy)
    # do lokálních souřadnic reliéfu (otočení zpět)
    u = gx * ca + gy * sa
    v = -gx * sa + gy * ca
    if region_shape == "ellipse":
        region = (u / hx) ** 2 + (v / hy) ** 2 <= 1.0
    else:
        region = (np.abs(u) <= hx) & (np.abs(v) <= hy)
    # obrázek: řádek 0 je nahoře (vzadu, +Y)
    col = (u / rw + 0.5) * ww - 0.5
    row = (0.5 - v / rh) * hh - 0.5
    hval = ndimage.map_coordinates(height01, [row, col], order=1, mode="constant", cval=0.0)
    z = np.where(region, -vyska + vyska * hval, 0.0).astype(np.float32)
    # mimo polotovar není materiál – pro dráhy se tváří jako vzduch hluboko dole
    outside = (gx + cx < 0) | (gx + cx > W) | (gy + cy < 0) | (gy + cy > L)
    if (region & outside).any():
        warnings.append("Oblast reliéfu přesahuje přes okraj polotovaru.")
    if vyska >= T:
        warnings.append(f"Výška reliéfu {vyska:g} mm není menší než tloušťka polotovaru {T:g} mm.")
    return ReliefSurface(z, float(x0), float(y0), float(res), region, (W, L, T), (rw, rh), vyska, warnings)
