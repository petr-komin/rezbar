"""Zubok – prstový spoj (box joint). Port generátoru ze zubok-online (client/src/core/zubok.js).

Dráha frézy je stejná jako v originále (ověřeno testem proti JS verzi), G-code ale
vypisuje post-processor rezbaru: žádné G0, posuv oříznutý na limit stroje, prodleva
po M3, hlavička pro LinuxCNC.

UPNUTÍ A NULA
─────────────
Prkno stojí čelem nahoru. X jde podél šířky prkna, Y přes jeho tloušťku, Z do
hloubky zubu. Nula se hledá dotykem frézy: fréza se ručně dojede na roh prkna,
takže materiál začíná o poloměr frézy dál (X = r, Y = r), Z0 = čelo prkna.

Prkno A má drážky od X0, prkno B je posunuté o šířku jednoho zubu – do sebe zapadnou.
Drvení: kladné = drážka užší, těsnější spoj; záporné = volnější.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..cam.machine import MachineConfig, Tool
from ..cam.toolpath import Move, Operation, Toolpath
from ..cam.zero import WorkZero, describe, shift_toolpath, zero_point
from ..model.features import ParamSpec

SAFE_Z = 4.0  # bezpečná výška nad čelem prkna (mm), stejně jako v zubok-online
EPS = 1e-9

PARAMS = [
    ParamSpec("tloustka_prkna", "Tloušťka prkna", "float", 12, 0.1, 500, "mm", "Tloušťka frézovaného materiálu"),
    ParamSpec("sirka_prkna", "Šířka prkna", "float", 28, 1, 2000, "mm", "Celková šířka, z níž se počítá šířka zubu"),
    ParamSpec("pocet_zubu", "Počet zubů", "int", 6, 1, 500, "", "Zuby a mezery dohromady"),
    ParamSpec("hloubka_zubu", "Hloubka zubu", "float", 5, 0.1, 200, "mm",
              "Jak hluboko frézuje zub – obvykle tloušťka protikusu"),
    ParamSpec("freza", "Průměr frézy", "float", 4, 0.1, 100, "mm", "Průměr válcové frézy"),
    ParamSpec("krok_vnoreni", "Krok vnoření", "float", 1, 0.01, 50, "mm", "Hloubka záběru na jeden průjezd"),
    ParamSpec("drveni", "Drvení", "float", 0, -1, 1, "mm",
              "Kladná hodnota = drážka užší (těsnější spoj), záporná = drážka širší (volnější spoj)"),
    ParamSpec("posuv", "Rychlost posuvu", "float", 300, 1, 1000, "mm/min", "Posuv frézy; stroj má limit 1000"),
]

DEFAULTS = {p.name: p.default for p in PARAMS}


@dataclass
class ZubokResult:
    a: Toolpath
    b: Toolpath
    sirka_zubku: float
    board: tuple[float, float, float, float, float, float]  # x0, x1, y0, y1, z0, z1 materiálu
    slots_a: list[tuple[float, float]] = field(default_factory=list)  # vyfrézované drážky v X
    slots_b: list[tuple[float, float]] = field(default_factory=list)


def coerce(params: dict) -> dict:
    out = dict(DEFAULTS)
    for p in PARAMS:
        if p.name in params and params[p.name] not in (None, ""):
            out[p.name] = p.coerce(params[p.name])
    return out


def check(params: dict, cfg: MachineConfig | None = None) -> tuple[list[str], list[str]]:
    """(chyby, varování) – co nejde vyjádřit rozsahem jednoho pole."""
    p = coerce(params)
    errors, warnings = [], []
    for spec in PARAMS:
        v = p[spec.name]
        if spec.min is not None and v < spec.min:
            errors.append(f"{spec.label}: minimum je {spec.min:g}")
        if spec.max is not None and v > spec.max:
            errors.append(f"{spec.label}: maximum je {spec.max:g}")
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    if sz - p["freza"] - 2 * max(p["drveni"], 0) < -EPS:
        errors.append(f"Fréza Ø{p['freza']:g} se nevejde do mezery široké {sz:.2f} mm (šířka zubu"
                      f"{' minus drvení' if p['drveni'] > 0 else ''}). Použijte menší frézu nebo méně zubů.")
    if cfg is not None:
        m = cfg.machine
        if p["posuv"] > m.max_feed:
            errors.append(f"Posuv {p['posuv']:g} překračuje limit stroje {m.max_feed:g} mm/min.")
    if p["krok_vnoreni"] > p["freza"]:
        warnings.append(f"Krok vnoření {p['krok_vnoreni']:g} mm je větší než průměr frézy – na dřevo hodně.")
    if p["hloubka_zubu"] > 3 * p["freza"] * 2.5:
        warnings.append("Hloubka zubu je vůči frézě velká – ověřte délku břitu.")
    return errors, warnings


class _Path:
    """Záznam pohybů jako v originále: chybějící osy se doplní z aktuální polohy."""

    def __init__(self, feed: float, rapid_feed: float):
        self.moves: list[Move] = []
        self.pos = (0.0, 0.0, SAFE_Z)
        self.feed = feed
        self.rapid_feed = rapid_feed

    def move(self, x=None, y=None, z=None, rapid=False):
        x = self.pos[0] if x is None else x
        y = self.pos[1] if y is None else y
        z = self.pos[2] if z is None else z
        if math.dist((x, y, z), self.pos) < 1e-9:
            return
        self.moves.append(Move("rapid" if rapid else "feed", x, y, z, self.rapid_feed if rapid else self.feed))
        self.pos = (x, y, z)


def _program(p: dict, ofs: float, cfg: MachineConfig, tool: Tool) -> tuple[Toolpath, list[tuple[float, float]]]:
    d = p["freza"]
    r = d / 2
    t = p["tloustka_prkna"]
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    feed = min(p["posuv"], cfg.machine.max_feed)
    rapid = min(cfg.machine.rapid_feed, cfg.machine.max_feed)
    path = _Path(feed, rapid)
    ops: list[Operation] = []
    slots = []

    def vrstva(x, z, leve):
        path.move(z=z)
        xL = x + d + leve
        xR = x + sz - p["drveni"]
        y_bot, y_top = r, t + r
        # obrys: levá stěna, horní líc, pravá stěna (obě stěny sousledně při M3)
        path.move(y=y_top)
        path.move(x=xR)
        path.move(y=y_bot)
        # zbytek mezi stěnami průjezdy skrz celou tloušťku, rozestup nejvýš d − 0,1
        mezery = max(1, math.ceil((xR - xL) / (d - 0.1) - EPS))
        krok = (xR - xL) / mezery
        y = y_bot
        for i in range(1, mezery):
            y = y_top if y == y_bot else y_bot
            path.move(x=xR - i * krok)
            path.move(y=y)
        path.move(x=xL, y=0)

    n = 0
    first = True
    while True:
        x = n * sz + ofs
        leve = 0.0 if first else p["drveni"]
        path.moves = []
        path.move(x + d + leve, 0, SAFE_Z, rapid=True)
        z = -p["krok_vnoreni"]
        while z > -p["hloubka_zubu"] + EPS:
            vrstva(x, z, leve)
            z -= p["krok_vnoreni"]
        vrstva(x, -p["hloubka_zubu"], leve)  # poslední vrstva vždy na plnou hloubku
        path.move(z=SAFE_Z, rapid=True)
        # drážka v souřadnicích stroje: od levé stěny po pravou (fréza ± r)
        slots.append((x + d + leve - r, x + sz - p["drveni"] + r))
        ops.append(Operation(f"drážka {len(ops) + 1}: X {x + d + leve - r:.3f}…{x + sz - p['drveni'] + r:.3f}",
                             path.moves))
        first = False
        n += 2
        if n * sz + ofs >= p["sirka_prkna"]:
            break
    path.moves = []
    path.move(0, 0, SAFE_Z, rapid=True)
    if path.moves:
        ops.append(Operation("návrat nad nulu", path.moves))
    return Toolpath(ops, tool, (0.0, 0.0, SAFE_Z)), slots


def generate(params: dict, cfg: MachineConfig) -> ZubokResult:
    p = coerce(params)
    errors, _ = check(p, cfg)
    if errors:
        raise ValueError("; ".join(errors))
    d = p["freza"]
    tool = Tool("Z", "Válcová", "flat", d, max(p["hloubka_zubu"] + 1, 15.0))
    sz = p["sirka_prkna"] / p["pocet_zubu"]
    a, sa = _program(p, 0.0, cfg, tool)
    b, sb = _program(p, sz, cfg, tool)
    r = d / 2
    board = (r, r + p["sirka_prkna"], r, r + p["tloustka_prkna"], -p["hloubka_zubu"], 0.0)
    return ZubokResult(a, b, sz, board, sa, sb)


DEFAULT_ZERO = WorkZero("LF", "top", True)  # jako v zubok-online: dotyk frézy na rohu prkna


def zero_offset(res: ZubokResult, zero: WorkZero) -> tuple[float, float, float]:
    """Poloha zvolené nuly v souřadnicích generátoru (ty mají nulu dotykem frézy na levém předním rohu)."""
    return zero_point(res.board, zero, res.a.tool.radius)


def gcode(params: dict, cfg: MachineConfig, nazev: str = "zubok",
          zero: WorkZero = DEFAULT_ZERO) -> tuple[str, str, ZubokResult]:
    """G-code pro prkno A a B."""
    from ..cam.gcode import to_gcode

    res = generate(params, cfg)
    p = coerce(params)
    off = zero_offset(res, zero)
    notes = [
        "zubok – prstový spoj",
        f"šířka zubu {res.sirka_zubku:.3f} mm, {p['pocet_zubu']} zubů, hloubka {p['hloubka_zubu']:g} mm",
        f"tloušťka prkna {p['tloustka_prkna']:g} mm, drvení {p['drveni']:g} mm, krok {p['krok_vnoreni']:g} mm",
        "prkno stojí čelem nahoru, X podél šířky prkna, Y přes tloušťku",
    ]
    note = describe(zero, p["freza"]).replace("horní plocha", "čelo prkna")
    ta = to_gcode(shift_toolpath(res.a, off), cfg, f"{nazev} – prkno A", notes=notes + ["prkno A"], zero_note=note)
    tb = to_gcode(shift_toolpath(res.b, off), cfg, f"{nazev} – prkno B",
                  notes=notes + ["prkno B (posunuté o jeden zub)"], zero_note=note)
    return ta, tb, res


def load_yml(path) -> dict:
    """Načte parametry ze .yml souboru zubok-online (název + parametry)."""
    import yaml

    from pathlib import Path

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("Soubor neobsahuje parametry.")
    out = {k: data[k] for k in DEFAULTS if k in data}
    if "nazev" in data:
        out["nazev"] = str(data["nazev"])
    return out
