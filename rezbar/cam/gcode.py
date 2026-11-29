"""Post-processor pro LinuxCNC (.ngc)."""
from __future__ import annotations

import datetime as _dt
import math
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .machine import MachineConfig, load_config
from .toolpath import Toolpath, generate_toolpath


def _n(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def to_gcode(tp: Toolpath, cfg: MachineConfig, title: str = "rezbar", material: str = "") -> str:
    m = cfg.machine
    t = tp.tool
    L: list[str] = ["%"]
    L.append(f"(rezbar – {title})")
    L.append(f"(vygenerováno {_dt.datetime.now():%Y-%m-%d %H:%M})")
    L.append(f"(nástroj {t.id}: {t.name}, Ø{_n(t.diameter)} mm, břit {_n(t.flute_length)} mm)")
    if material:
        L.append(f"(materiál: {material})")
    L.append("(nula obrobku G54: levý přední roh polotovaru, Z0 = horní plocha)")
    L.append(f"(max. posuv stroje {_n(m.max_feed)} mm/min – přejezdy jako G1)")
    for w in tp.warnings:
        L.append(f"(VAROVÁNÍ: {w})")
    L.append("G21 G90 G17 G94 G40 G49 G54 G91.1")
    L.append(f"G64 P{_n(m.g64_p)}")
    if m.emit_tool_change:
        L.append(f"T{re.sub(r'[^0-9]', '', t.id) or '1'} M6")
    state = {"f": None, "mode": None}
    names = [a.name for a in m.axes]

    def feed_word(f: float) -> str:
        f = min(f, m.max_feed)
        if state["f"] is None or abs(state["f"] - f) > 1e-6:
            state["f"] = f
            return f" F{_n(f)}"
        return ""

    def linear(x, y, z, f, rapid=False) -> str:
        if rapid and not m.rapid_as_g1:
            return f"G0 X{_n(x)} Y{_n(y)} Z{_n(z)}"
        return f"G1 X{_n(x)} Y{_n(y)} Z{_n(z)}" + feed_word(f)

    sz = tp.start[2]
    L.append(f"G1 Z{_n(sz)}" + feed_word(m.rapid_feed) + "  (nejdřív zvednout do bezpečné výšky)")
    L.append(f"M3 S{_n(m.spindle_rpm)}")
    L.append(f"G4 P{_n(m.spindle_dwell)}")
    pos = tp.start
    for op in tp.operations:
        L.append(f"({op.name})")
        for mv in op.moves:
            if mv.kind == "arc":
                i, j = mv.cx - pos[0], mv.cy - pos[1]
                code = "G2" if mv.cw else "G3"
                zw = f" Z{_n(mv.z)}" if abs(mv.z - pos[2]) > 1e-9 else ""
                L.append(f"{code} X{_n(mv.x)} Y{_n(mv.y)}{zw} I{_n(i)} J{_n(j)}" + feed_word(mv.f))
            else:
                L.append(linear(mv.x, mv.y, mv.z, mv.f, mv.kind == "rapid"))
            pos = (mv.x, mv.y, mv.z)
    L.append(linear(pos[0], pos[1], max(pos[2], m.safe_z), m.rapid_feed, True))
    L.append("M5")
    L.append("M2")
    L.append("%")
    _ = names
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------ kontrola
@dataclass
class GcodeReport:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    extents: dict = field(default_factory=dict)
    max_feed: float = 0.0
    rs274: str = ""


_WORD = re.compile(r"([A-Z])\s*(-?\d+(?:\.\d*)?)")


def check_gcode(text: str, cfg: MachineConfig) -> GcodeReport:
    """Vlastní kontrola: posuvy pod limitem, konzistentní oblouky, meze os."""
    m = cfg.machine
    rep = GcodeReport(ok=True)
    pos = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    ext = {a: [math.inf, -math.inf] for a in pos}
    feed = None
    for ln, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"\(.*?\)", "", raw).strip().upper()
        if not line or line == "%":
            continue
        words = _WORD.findall(line)
        g = [float(v) for k, v in words if k == "G"]
        vals = {k: float(v) for k, v in words if k != "G"}
        if "F" in vals:
            feed = vals["F"]
            rep.max_feed = max(rep.max_feed, feed)
            if feed > m.max_feed + 1e-9:
                rep.errors.append(f"ř. {ln}: posuv F{feed:g} překračuje limit {m.max_feed:g}")
        if 0 in g and not m.rapid_as_g1:
            pass
        elif 0 in g:
            rep.errors.append(f"ř. {ln}: G0 je zakázané (rychloposuv by překročil limit stroje)")
        new = dict(pos)
        for a in ("X", "Y", "Z"):
            if a in vals:
                new[a] = vals[a]
        if 2 in g or 3 in g:
            cx, cy = pos["X"] + vals.get("I", 0.0), pos["Y"] + vals.get("J", 0.0)
            r0 = math.hypot(pos["X"] - cx, pos["Y"] - cy)
            r1 = math.hypot(new["X"] - cx, new["Y"] - cy)
            if abs(r0 - r1) > 0.002:
                rep.errors.append(f"ř. {ln}: nekonzistentní oblouk (r {r0:.4f} vs {r1:.4f})")
            # krajní body oblouku jen v úhlech, které oblouk skutečně prochází
            a0 = math.atan2(pos["Y"] - cy, pos["X"] - cx)
            a1 = math.atan2(new["Y"] - cy, new["X"] - cx)
            if 2 in g:
                sweep = (a0 - a1) % (2 * math.pi) or 2 * math.pi
                a_start = a1
            else:
                sweep = (a1 - a0) % (2 * math.pi) or 2 * math.pi
                a_start = a0
            for k, (a, v) in enumerate((("X", cx + r0), ("Y", cy + r0), ("X", cx - r0), ("Y", cy - r0))):
                if (k * math.pi / 2 - a_start) % (2 * math.pi) <= sweep + 1e-9:
                    ext[a][0] = min(ext[a][0], v)
                    ext[a][1] = max(ext[a][1], v)
        if any(gg in (1, 2, 3) for gg in g) and feed is None:
            rep.errors.append(f"ř. {ln}: pohyb bez nastaveného posuvu")
        for a in pos:
            ext[a][0] = min(ext[a][0], new[a])
            ext[a][1] = max(ext[a][1], new[a])
        pos = new
    rep.extents = {a: (round(v[0], 3), round(v[1], 3)) for a, v in ext.items() if v[0] != math.inf}
    for axis in m.axes:
        if axis.name not in rep.extents:
            continue
        off = m.work_offset.get(axis.name, 0.0)
        lo, hi = rep.extents[axis.name]
        if lo + off < axis.min - 1e-6 or hi + off > axis.max + 1e-6:
            rep.errors.append(
                f"Osa {axis.name}: dráhy {lo:g}…{hi:g} (+ nula {off:g}) vyjíždějí mimo rozsah {axis.min:g}…{axis.max:g}")
    rep.rs274 = run_rs274(text)
    rep.ok = not rep.errors
    return rep


def run_rs274(text: str) -> str:
    """Ověření interpretem LinuxCNC `rs274`, je-li nainstalovaný."""
    exe = shutil.which("rs274")
    if not exe:
        return "rs274 není k dispozici – přeskočeno"
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "prog.ngc"
        out = Path(td) / "out.txt"
        src.write_text(text, encoding="utf-8")
        try:
            r = subprocess.run([exe, str(src), str(out)], input="3\n", capture_output=True, text=True, timeout=60)
        except (subprocess.TimeoutExpired, OSError) as e:
            return f"rs274 selhal: {e}"
        msg = (r.stdout + r.stderr).strip()
        if r.returncode != 0 or "error" in msg.lower():
            return f"rs274 hlásí chybu: {msg[-500:]}"
        return "rs274: OK"


def generate_gcode(project, cfg: MachineConfig | None = None) -> tuple[str, Toolpath, GcodeReport]:
    cfg = cfg or load_config()
    tp = generate_toolpath(project, cfg)
    mat = cfg.material(project.stock.material)
    text = to_gcode(tp, cfg, project.name, f"{mat.name}, tl. {project.stock.thickness:g} mm")
    rep = check_gcode(text, cfg)
    return text, tp, rep
