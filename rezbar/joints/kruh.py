"""Válec a díra – kruhová drážka kolem středu. Port ze zubok-online (core/valec.js, core/dira.js).

NULA: X0 Y0 = STŘED válce / díry, Z0 = povrch obrobku.

Válec: uprostřed zůstane válec o průměru D. Střed frézy jede po kružnici
Rc = D/2 + r, oběh G2 (po směru hodin) – sousledně vůči stěně válce.

Díra: výsledná díra o průměru D, špunt uprostřed je odpad. Rc = D/2 − r,
oběh G3 (proti směru hodin) – sousledně na vnitřní stěně díry. U průchozí díry
se špunt v poslední vrstvě uvolní – přichytit nebo hlídat.

Po vrstvách: zanoření kolmo v bodě (Rc, 0), celý kruh dvěma půloblouky,
poslední vrstva vždy přesně na plné hloubce. Stejná dráha jako v originále,
G-code přes post-processor rezbaru (bez G0, limit posuvu).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..cam.machine import MachineConfig, Tool
from ..cam.toolpath import Move, Operation, Toolpath
from ..cam.zero import ANCHOR_LABEL, WorkZero, shift_toolpath
from ..model.features import ParamSpec

SAFE_Z = 4.0
NAJETI_Z = 0.5  # odkud se zanořuje posuvem (mm nad povrchem)
EPS = 1e-9

# poloha středu od hran obrobku – použije se, když nula není ve středu
POSITION = [
    ParamSpec("stred_x", "Střed od hrany v X", "float", 30, 0, 5000, "mm",
              "Vzdálenost středu válce/díry od hrany, na které je nula (levá nebo pravá)"),
    ParamSpec("stred_y", "Střed od hrany v Y", "float", 30, 0, 5000, "mm",
              "Vzdálenost středu válce/díry od hrany, na které je nula (přední nebo zadní)"),
]

_COMMON = [
    ParamSpec("hloubka_vnoreni", "Hloubka vnoření", "float", 8, 0.1, 200, "mm", "Do jaké hloubky fréza jede"),
    ParamSpec("freza", "Průměr frézy", "float", 4, 0.1, 100, "mm", "Průměr válcové frézy"),
    ParamSpec("krok_vnoreni", "Krok vnoření", "float", 0.5, 0.01, 50, "mm", "Hloubka záběru na jeden oběh"),
    ParamSpec("posuv", "Rychlost posuvu", "float", 200, 1, 1000, "mm/min", "Posuv frézy; stroj má limit 1000"),
]

PARAMS = {
    "valec": [ParamSpec("prumer_valce", "Průměr válce", "float", 10, 0.1, 2000, "mm",
                        "Válec, který zůstane uprostřed")] + _COMMON,
    "dira": [ParamSpec("prumer_diry", "Průměr díry", "float", 20, 0.2, 2000, "mm",
                       "Výsledný průměr díry; musí být větší než fréza")] + _COMMON,
}
LABEL = {"valec": "Válec", "dira": "Díra"}


@dataclass
class KruhResult:
    tp: Toolpath
    rc: float  # poloměr dráhy středu frézy
    r_hotovy: float  # poloměr hotového válce / díry
    hloubka: float


def coerce(kind: str, params: dict) -> dict:
    out = {p.name: p.default for p in PARAMS[kind]}
    for p in PARAMS[kind]:
        if p.name in params and params[p.name] not in (None, ""):
            out[p.name] = p.coerce(params[p.name])
    return out


def check(kind: str, params: dict, cfg: MachineConfig | None = None) -> tuple[list[str], list[str]]:
    p = coerce(kind, params)
    errors, warnings = [], []
    for spec in PARAMS[kind]:
        v = p[spec.name]
        if spec.min is not None and v < spec.min:
            errors.append(f"{spec.label}: minimum je {spec.min:g}")
        if spec.max is not None and v > spec.max:
            errors.append(f"{spec.label}: maximum je {spec.max:g}")
    if kind == "dira" and p["prumer_diry"] <= p["freza"]:
        errors.append("Průměr díry musí být větší než průměr frézy.")
    if kind == "dira" and p["prumer_diry"] > 2 * p["freza"]:
        warnings.append(f"Uprostřed zůstane volný špunt Ø{p['prumer_diry'] - 2 * p['freza']:.1f} mm – "
                        "u průchozí díry ho přichyťte.")
    if cfg is not None and p["posuv"] > cfg.machine.max_feed:
        errors.append(f"Posuv {p['posuv']:g} překračuje limit stroje {cfg.machine.max_feed:g} mm/min.")
    if p["krok_vnoreni"] > p["freza"] / 2:
        warnings.append("Krok vnoření je větší než poloměr frézy – fréza se zanořuje kolmo, na dřevo hodně.")
    return errors, warnings


def _levels(hloubka: float, krok: float) -> list[float]:
    out = []
    z = krok
    while z < hloubka - EPS:
        out.append(z)
        z += krok
    out.append(hloubka)
    return out


def generate(kind: str, params: dict, cfg: MachineConfig) -> KruhResult:
    p = coerce(kind, params)
    errors, _ = check(kind, p, cfg)
    if errors:
        raise ValueError("; ".join(errors))
    d = p["freza"]
    r = d / 2
    if kind == "valec":
        R = p["prumer_valce"] / 2
        rc, cw = R + r, True
    else:
        R = p["prumer_diry"] / 2
        rc, cw = R - r, False
    feed = min(p["posuv"], cfg.machine.max_feed)
    rapid = min(cfg.machine.rapid_feed, cfg.machine.max_feed)
    h = p["hloubka_vnoreni"]
    levels = _levels(h, p["krok_vnoreni"])
    mv: list[Move] = [Move("rapid", rc, 0, SAFE_Z, rapid), Move("rapid", rc, 0, NAJETI_Z, rapid)]
    for z in levels:
        mv.append(Move("feed", rc, 0, -z, feed))
        mv.append(Move("arc", -rc, 0, -z, feed, 0.0, 0.0, cw))
        mv.append(Move("arc", rc, 0, -z, feed, 0.0, 0.0, cw))
    ops = [Operation(f"{LABEL[kind].lower()} Ø{2 * R:g}: dráha středu frézy R{rc:g}, {len(levels)} vrstev", mv),
           Operation("návrat nad nulu", [Move("rapid", rc, 0, SAFE_Z, rapid), Move("rapid", 0, 0, SAFE_Z, rapid)])]
    tool = Tool("Z", "Válcová", "flat", d, max(h + 1, 15.0))
    return KruhResult(Toolpath(ops, tool, (0.0, 0.0, SAFE_Z)), rc, R, h)


def zero_offset(zero: WorkZero, sx: float, sy: float, tool_r: float) -> tuple[float, float, float]:
    """Poloha nuly v souřadnicích generátoru (střed válce/díry = 0,0). Z0 je vždy povrch."""
    t = tool_r if zero.touch else 0.0
    x = {"L": -sx - t, "C": 0.0, "R": sx + t}[zero.xy[0]]
    y = {"F": -sy - t, "C": 0.0, "B": sy + t}[zero.xy[1]]
    return (x, y, 0.0)


def zero_note(kind: str, zero: WorkZero, sx: float, sy: float, d: float) -> str:
    co = "válce" if kind == "valec" else "díry"
    if zero.xy == "CC":
        return f"X0 Y0 = STŘED {co}, Z0 = povrch"
    parts = [f"{ANCHOR_LABEL[zero.xy]} obrobku, Z0 = povrch"]
    if zero.xy[0] != "C":
        parts.append(f"střed {co} {sx:g} mm od {'levé' if zero.xy[0] == 'L' else 'pravé'} hrany")
    if zero.xy[1] != "C":
        parts.append(f"{sy:g} mm od {'přední' if zero.xy[1] == 'F' else 'zadní'} hrany")
    if zero.touch:
        parts.append(f"X/Y dotykem boku frézy Ø{d:g} na hranu")
    return "; ".join(parts)


def gcode(kind: str, params: dict, cfg: MachineConfig, nazev: str | None = None,
          zero: WorkZero = WorkZero("CC"), center: tuple[float, float] = (0.0, 0.0)) -> tuple[str, KruhResult]:
    from ..cam.gcode import to_gcode

    res = generate(kind, params, cfg)
    p = coerce(kind, params)
    off = zero_offset(zero, center[0], center[1], p["freza"] / 2)
    if kind == "valec":
        notes = [f"válec Ø{2 * res.r_hotovy:g} mm, drážka kolem do hloubky {res.hloubka:g} mm"]
    else:
        notes = [f"díra Ø{2 * res.r_hotovy:g} mm do hloubky {res.hloubka:g} mm, špunt uprostřed je odpad"]
    notes.append(f"fréza Ø{p['freza']:g}, krok {p['krok_vnoreni']:g} mm, posuv {p['posuv']:g} mm/min")
    text = to_gcode(shift_toolpath(res.tp, off), cfg, nazev or LABEL[kind], notes=notes,
                    zero_note=zero_note(kind, zero, center[0], center[1], p["freza"]))
    return text, res
