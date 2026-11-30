"""Nula obrobku (G54): kde ji obsluha nastaví na obrobku a jak se podle ní posunou dráhy.

Nula se vždy nastavuje ručně na stroji. Program jen musí vědět, kde na obrobku je:

- `xy` – bod na obrysu obrobku: L/C/R (levá hrana, střed, pravá hrana v X)
  a F/C/B (přední hrana, střed, zadní hrana v Y), např. "LF" = levý přední roh;
- `z` – "top" (Z0 = horní plocha) nebo "bottom" (Z0 = spodní plocha, stůl / obětní deska);
- `touch` – nula se hledá dotykem boku frézy na hranu: osa frézy pak stojí
  o poloměr frézy vedle hrany (mimo materiál). Platí jen pro osy, kde nula leží
  na hraně, ne ve středu.

Dráhy se počítají v souřadnicích návrhu a teprve G-code se posune tak, aby
zvolený bod byl X0 Y0 Z0.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .toolpath import Move, Operation, Toolpath

ANCHORS = ["LB", "CB", "RB", "LC", "CC", "RC", "LF", "CF", "RF"]  # pořadí mřížky shora (zadní řada)
ANCHOR_LABEL = {
    "LF": "levý přední roh", "CF": "střed přední hrany", "RF": "pravý přední roh",
    "LC": "střed levé hrany", "CC": "střed", "RC": "střed pravé hrany",
    "LB": "levý zadní roh", "CB": "střed zadní hrany", "RB": "pravý zadní roh",
}
Z_LABEL = {"top": "horní plocha", "bottom": "spodní plocha (stůl)"}


@dataclass(frozen=True)
class WorkZero:
    xy: str = "LF"
    z: str = "top"
    touch: bool = False

    def __post_init__(self):
        if self.xy not in ANCHOR_LABEL:
            raise ValueError(f"Neznámá poloha nuly '{self.xy}' (možnosti: {', '.join(ANCHORS)}).")
        if self.z not in Z_LABEL:
            raise ValueError(f"Neznámá nula Z '{self.z}' (možnosti: top, bottom).")


def zero_point(bbox, zero: WorkZero, tool_r: float = 0.0) -> tuple[float, float, float]:
    """Poloha nuly v souřadnicích návrhu. bbox = (x0, x1, y0, y1, z0, z1) obrobku."""
    x0, x1, y0, y1, z0, z1 = bbox
    t = tool_r if zero.touch else 0.0
    ax, ay = zero.xy[0], zero.xy[1]
    x = {"L": x0 - t, "C": (x0 + x1) / 2, "R": x1 + t}[ax]
    y = {"F": y0 - t, "C": (y0 + y1) / 2, "B": y1 + t}[ay]
    z = z1 if zero.z == "top" else z0
    return (x, y, z)


def describe(zero: WorkZero, tool_d: float = 0.0) -> str:
    s = f"{ANCHOR_LABEL[zero.xy]}, Z0 = {Z_LABEL[zero.z]}"
    if zero.touch and zero.xy != "CC":
        s += f"; X/Y dotykem boku frézy Ø{tool_d:g} na hranu (osa frézy {tool_d / 2:g} mm vedle hrany)"
    return s


def shift_toolpath(tp: Toolpath, p: tuple[float, float, float]) -> Toolpath:
    """Posune všechny pohyby tak, aby bod p byl nula."""
    dx, dy, dz = p
    if abs(dx) < 1e-12 and abs(dy) < 1e-12 and abs(dz) < 1e-12:
        return tp
    ops = [Operation(op.name, [replace(m, x=m.x - dx, y=m.y - dy, z=m.z - dz, cx=m.cx - dx, cy=m.cy - dy)
                               for m in op.moves]) for op in tp.operations]
    s = tp.start
    return Toolpath(ops, tp.tool, (s[0] - dx, s[1] - dy, s[2] - dz), list(tp.warnings))
