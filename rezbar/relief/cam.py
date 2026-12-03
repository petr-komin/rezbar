"""Dráhy pro reliéf: hrubování válcovou frézou po vrstvách, dokončení kulovou frézou v řádcích.

Obojí stojí na „dráze hrotu“ – pro každý bod mřížky nejnižší výška hrotu frézy,
při které se fréza nikde nezařízne pod požadovaný povrch (drop cutter). Počítá se
jako šedotónová dilatace povrchu tvarem frézy: válcová = plný kruh, kulová =
polokoule. Díky tomu dokončení nepodřezává strmé svahy a hrubování nechá
přídavek všude, i na bocích.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from ..cam.machine import MachineConfig, Tool
from ..cam.toolpath import Move, Operation, Toolpath
from ..model.features import ParamSpec
from .heightmap import ReliefSurface

SAFE_Z = 5.0  # nad horní plochou
EPS = 1e-4

CAM_PARAMS = [
    ParamSpec("hrubovani", "Hrubovat", "bool", True,
              help="Nejdřív hrubě vybrat válcovou frézou, kulová pak bere jen přídavek"),
    ParamSpec("pridavek", "Přídavek na dokončení", "float", 0.5, 0.0, 5.0, "mm",
              "Kolik materiálu nechá hrubování nad hotovým povrchem"),
    ParamSpec("krok_dolu", "Krok dolů (hrubování)", "float", 2.0, 0.1, 20.0, "mm", "Hloubka jedné vrstvy"),
    ParamSpec("rozestup_hrub", "Rozestup řádků (hrubování)", "float", 40.0, 5.0, 90.0, "% D",
              "Rozestup sousedních průjezdů v procentech průměru válcové frézy"),
    ParamSpec("posuv_hrub", "Posuv hrubování", "float", 400.0, 10, 1000, "mm/min"),
    ParamSpec("krok_dok", "Rozestup řádků (dokončení)", "float", 0.3, 0.02, 5.0, "mm",
              "Menší = hladší povrch, ale delší frézování. Hřebínek mezi řádky se ukáže v souhrnu"),
    ParamSpec("posuv_dok", "Posuv dokončení", "float", 600.0, 10, 1000, "mm/min"),
    ParamSpec("posuv_zanor", "Posuv zanoření", "float", 150.0, 10, 1000, "mm/min"),
    ParamSpec("krizem", "Dokončit i křížem (Y)", "bool", False,
              help="Druhý průchod kolmo na první – hladší, ale dvojnásobná doba"),
]


# ------------------------------------------------------------------ drop cutter
def _offsets(tool: Tool, res: float):
    """(dy, dx, pokles) pro body pod frézou: pokles = o kolik je povrch frézy výš než hrot."""
    R = tool.radius
    k = int(math.floor(R / res + 1e-9))
    out = []
    for dy in range(-k, k + 1):
        for dx in range(-k, k + 1):
            r = math.hypot(dx, dy) * res
            if r > R + 1e-9:
                continue
            lift = R - math.sqrt(max(R * R - r * r, 0.0)) if tool.type == "ball" else 0.0
            out.append((dy, dx, lift))
    return out


def tip_surface(z: np.ndarray, res: float, tool: Tool) -> np.ndarray:
    """Nejnižší možná výška hrotu nad každým bodem mřížky (mimo mřížku = horní plocha 0)."""
    if tool.type == "flat":
        # plný kruh: max přes řádky kruhu z 1D maxima (rychlé, nezávislé na průměru)
        R = tool.radius
        k = int(math.floor(R / res + 1e-9))
        pad = np.pad(z, k, constant_values=0.0)
        out = np.full(z.shape, -np.inf, dtype=np.float32)
        for dy in range(-k, k + 1):
            half = int(math.floor(math.sqrt(max(R * R - (dy * res) ** 2, 0.0)) / res + 1e-9))
            rows = pad[k + dy: k + dy + z.shape[0], :]
            m = ndimage.maximum_filter1d(rows, 2 * half + 1, axis=1, mode="constant", cval=0.0)
            np.maximum(out, m[:, k: k + z.shape[1]], out=out)
        return out
    offs = _offsets(tool, res)
    k = max(max(abs(dy), abs(dx)) for dy, dx, _ in offs)
    pad = np.pad(z, k, constant_values=0.0)
    out = np.full(z.shape, -np.inf, dtype=np.float32)
    ny, nx = z.shape
    for dy, dx, lift in offs:
        np.maximum(out, pad[k + dy: k + dy + ny, k + dx: k + dx + nx] - np.float32(lift), out=out)
    return out


def machined_surface(tip: np.ndarray, res: float, tool: Tool) -> np.ndarray:
    """Povrch, který fréza skutečně nechá, když hrot projede všude po `tip` (simulace)."""
    offs = _offsets(tool, res)
    k = max(max(abs(dy), abs(dx)) for dy, dx, _ in offs)
    pad = np.pad(tip, k, constant_values=0.0)
    out = np.full(tip.shape, np.inf, dtype=np.float32)
    ny, nx = tip.shape
    for dy, dx, lift in offs:
        np.minimum(out, pad[k + dy: k + dy + ny, k + dx: k + dx + nx] + np.float32(lift), out=out)
    return np.minimum(out, 0.0)


# ------------------------------------------------------------------ pomocné
def _simplify(pts: np.ndarray, tol: float) -> np.ndarray:
    """Douglas–Peucker pro body (s, z) jedné řady – vyhodí body ležící na přímce."""
    n = len(pts)
    if n <= 2:
        return pts
    keep = np.zeros(n, bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        p0, p1 = pts[a], pts[b]
        seg = pts[a + 1: b]
        d = p1 - p0
        L = math.hypot(d[0], d[1])
        if L < 1e-12:
            dist = np.hypot(seg[:, 0] - p0[0], seg[:, 1] - p0[1])
        else:
            dist = np.abs(d[0] * (seg[:, 1] - p0[1]) - d[1] * (seg[:, 0] - p0[0])) / L
        i = int(np.argmax(dist))
        if dist[i] > tol:
            m = a + 1 + i
            keep[m] = True
            stack.append((a, m))
            stack.append((m, b))
    return pts[keep]


def _stairs(pts: np.ndarray, res: float) -> np.ndarray:
    """Strmé úseky (nad 45°) jako schod: vodorovně ve vyšší výšce, pak svisle.

    Mezi body mřížky se dráha hrotu u strmé stěny mění skokem; šikmá přímka by
    se do stěny zařízla až o rozestup mřížky.
    """
    dz = np.diff(pts[:, 1])
    steep = np.abs(dz) > res
    if not steep.any():
        return pts
    out = [pts[0]]
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        if steep[i - 1]:
            out.append((b[0], a[1]) if b[1] < a[1] else (a[0], b[1]))
        out.append(b)
    return np.asarray(out, dtype=float)


def _runs(mask_1d: np.ndarray) -> list[tuple[int, int]]:
    """Souvislé úseky True jako (začátek, konec) včetně."""
    if not mask_1d.any():
        return []
    d = np.diff(np.concatenate([[0], mask_1d.astype(np.int8), [0]]))
    starts = np.nonzero(d == 1)[0]
    ends = np.nonzero(d == -1)[0] - 1
    return list(zip(starts.tolist(), ends.tolist()))


def _line_ok(mask, a, b) -> bool:
    """Celá úsečka v masce – včetně všech bodů mřížky kolem ní (i u šikmé čáry)."""
    n = 4 * (max(abs(b[0] - a[0]), abs(b[1] - a[1])) + 1)
    r = np.linspace(a[0], b[0], n)
    c = np.linspace(a[1], b[1], n)
    for ri in (np.floor(r), np.ceil(r)):
        for ci in (np.floor(c), np.ceil(c)):
            if not mask[ri.astype(int), ci.astype(int)].all():
                return False
    return True


def _connect(mask, a, b):
    """Přejezd v hloubce bez zvednutí: přímo, nebo do pravého úhlu (přes roh). None = nejde."""
    if _line_ok(mask, a, b):
        return [b]
    for corner in ((b[0], a[1]), (a[0], b[1])):
        if _line_ok(mask, a, corner) and _line_ok(mask, corner, b):
            return [corner, b]
    return None


class _B:
    def __init__(self, rapid: float, maxf: float):
        self.moves: list[Move] = []
        self.pos = (0.0, 0.0, SAFE_Z)
        self.rapid_f = min(rapid, maxf)
        self.maxf = maxf

    def go(self, x, y, z, f=None):
        if math.dist((x, y, z), self.pos) < 1e-6:
            return
        if f is None:
            self.moves.append(Move("rapid", x, y, z, self.rapid_f))
        else:
            self.moves.append(Move("feed", x, y, z, min(f, self.maxf)))
        self.pos = (x, y, z)


# ------------------------------------------------------------------ dokončení
def finish_path(surf: ReliefSurface, tip: np.ndarray, tool: Tool, p: dict, cfg: MachineConfig,
                along: str = "x") -> list[Move]:
    m = cfg.machine
    res = surf.res
    step = max(1, int(round(p["krok_dok"] / res)))
    feed, plunge = p["posuv_dok"], p["posuv_zanor"]
    clear = m.clearance
    b = _B(m.rapid_feed, m.max_feed)
    reg = ndimage.binary_dilation(surf.region, iterations=1)
    T = tip if along == "x" else tip.T
    R = reg if along == "x" else reg.T
    o_s, o_r = (surf.x0, surf.y0) if along == "x" else (surf.y0, surf.x0)
    rows = np.nonzero(R.any(axis=1))[0]
    if not len(rows):
        return []
    rows = np.arange(rows[0], rows[-1] + 1, step)
    if rows[-1] != np.nonzero(R.any(axis=1))[0][-1]:
        rows = np.append(rows, np.nonzero(R.any(axis=1))[0][-1])
    flip = False
    last = None  # (index řady, index sloupce, z)

    def xy(r, s):
        return (o_s + s * res, o_r + r * res) if along == "x" else (o_r + r * res, o_s + s * res)

    for r in rows:
        line = T[r]
        cut = R[r] & (line < -EPS)
        runs = _runs(cut)
        if flip:
            runs = [(e, s) for s, e in reversed(runs)]
        for s0, s1 in runs:
            idx = np.arange(s0, s1 + (1 if s1 >= s0 else -1), 1 if s1 >= s0 else -1)
            zs = line[idx]
            # spojit s předchozím koncem přímo, je-li blízko (přes nejvyšší bod mezi nimi)
            x, y = xy(r, idx[0])
            if last is not None and abs(last[0] - r) <= step and abs(last[1] - idx[0]) <= step:
                lo_r, hi_r = sorted((last[0], r))
                lo_s, hi_s = sorted((last[1], idx[0]))
                zmax = float(T[lo_r: hi_r + 1, lo_s: hi_s + 1].max())
                if zmax > b.pos[2]:
                    b.go(b.pos[0], b.pos[1], zmax, plunge)
                b.go(x, y, max(zmax, float(zs[0])), feed)
                b.go(x, y, float(zs[0]), plunge)
            else:
                if b.moves:
                    b.go(b.pos[0], b.pos[1], clear)
                b.go(x, y, clear)
                b.go(x, y, float(zs[0]), plunge)
            pts = _simplify(_stairs(np.column_stack([idx * res, zs]), res), 0.005)
            for sv, zv in pts[1:]:
                x, y = xy(r, sv / res)
                b.go(x, y, float(zv), feed)
            last = (r, idx[-1], float(zs[-1]))
        flip = not flip
    if b.moves:
        b.go(b.pos[0], b.pos[1], SAFE_Z)
    return b.moves


# ------------------------------------------------------------------ hrubování
def rough_path(surf: ReliefSurface, tool: Tool, p: dict, cfg: MachineConfig) -> tuple[list[Move], np.ndarray]:
    """Vrstvy po `krok_dolu`, v každé řádky tam, kde smí střed válcové frézy na tu hloubku."""
    m = cfg.machine
    res = surf.res
    target = tip_surface(surf.z, res, tool) + p["pridavek"]
    reg = ndimage.binary_dilation(surf.region, iterations=int(math.ceil(tool.radius / res)))
    zmin = float(target[reg].min()) if reg.any() else 0.0
    if zmin >= -EPS:
        return [], target
    step = p["krok_dolu"]
    levels = []
    z = -step
    while z > zmin + EPS:
        levels.append(z)
        z -= step
    levels.append(zmin)
    rstep = max(1, int(round(tool.diameter * p["rozestup_hrub"] / 100.0 / res)))
    feed, plunge = p["posuv_hrub"], p["posuv_zanor"]
    clear = m.clearance
    b = _B(m.rapid_feed, m.max_feed)
    prev_mask = np.zeros(surf.z.shape, bool)
    prev_z = 0.0
    for zl in levels:
        mask = reg & (target <= zl + EPS)
        rows = np.nonzero(mask.any(axis=1))[0]
        if not len(rows):
            prev_mask, prev_z = mask, zl
            continue
        rr = np.arange(rows[0], rows[-1] + 1, rstep)
        if rr[-1] != rows[-1]:
            rr = np.append(rr, rows[-1])
        flip = False
        last = None
        for r in rr:
            runs = _runs(mask[r])
            if flip:
                runs = [(e, s) for s, e in reversed(runs)]
            for s0, s1 in runs:
                xa, xb = surf.x0 + s0 * res, surf.x0 + s1 * res
                y = surf.y0 + r * res
                via = None
                if last is not None and b.pos[2] == zl:
                    via = _connect(mask, last, (r, s0))
                if via is not None:
                    for vr, vs in via:
                        b.go(surf.x0 + vs * res, surf.y0 + vr * res, zl, feed)
                else:
                    if b.moves:
                        b.go(b.pos[0], b.pos[1], clear)
                    b.go(xa, y, clear)
                    above = (prev_z + 0.5) if prev_mask[r, s0] else 0.5
                    b.go(xa, y, min(above, clear))
                    b.go(xa, y, zl, plunge)
                b.go(xb, y, zl, feed)
                last = (r, s1)
            flip = not flip
        prev_mask, prev_z = mask, zl
    if b.moves:
        b.go(b.pos[0], b.pos[1], SAFE_Z)
    return b.moves, target


# ------------------------------------------------------------------ celek
@dataclass
class ReliefJob:
    rough: Toolpath | None
    finish: Toolpath
    tip_finish: np.ndarray
    scallop: float
    warnings: list[str]


def plan(surf: ReliefSurface, rough_tool: Tool | None, finish_tool: Tool, p: dict, cfg: MachineConfig) -> ReliefJob:
    warnings = list(surf.warnings)
    if finish_tool.type != "ball":
        warnings.append(f"Dokončovací fréza {finish_tool.name} není kulová – povrch bude stupňovitý.")
    depth = float(-surf.z.min())
    for t in (rough_tool, finish_tool):
        if t is not None and depth > t.flute_length:
            warnings.append(f"Reliéf je hluboký {depth:.1f} mm, fréza {t.name} má břit jen {t.flute_length:g} mm.")
    rough = None
    if p["hrubovani"] and rough_tool is not None:
        mv, _ = rough_path(surf, rough_tool, p, cfg)
        if mv:
            rough = Toolpath([Operation(f"hrubování {rough_tool.name}, vrstvy po {p['krok_dolu']:g} mm, "
                                        f"přídavek {p['pridavek']:g} mm", mv)],
                             rough_tool, (0.0, 0.0, SAFE_Z))
    tip = tip_surface(surf.z, surf.res, finish_tool)
    ops = [Operation(f"dokončení {finish_tool.name} podél X, rozestup {p['krok_dok']:g} mm",
                     finish_path(surf, tip, finish_tool, p, cfg, "x"))]
    if p["krizem"]:
        ops.append(Operation(f"dokončení {finish_tool.name} podél Y", finish_path(surf, tip, finish_tool, p, cfg, "y")))
    s = max(1, int(round(p["krok_dok"] / surf.res))) * surf.res
    R = finish_tool.radius
    scallop = R - math.sqrt(max(R * R - (s / 2) ** 2, 0.0)) if finish_tool.type == "ball" else 0.0
    return ReliefJob(rough, Toolpath(ops, finish_tool, (0.0, 0.0, SAFE_Z)), tip, scallop, warnings)
