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


def _safe_comment(line: str) -> str:
    """LinuxCNC nepovolí vnořené závorky v komentáři – vnitřní ( ) se nahradí [ ]."""
    if line.startswith("(") and line.endswith(")"):
        inner = line[1:-1].replace("(", "[").replace(")", "]").replace("\n", " ")
        return f"({inner})"
    return line


def to_gcode(tp: Toolpath, cfg: MachineConfig, title: str = "rezbar", material: str = "",
             notes: list[str] | None = None,
             zero_note: str = "levý přední roh polotovaru, Z0 = horní plocha") -> str:
    m = cfg.machine
    t = tp.tool
    L: list[str] = ["%"]
    L.append(f"(rezbar – {title})")
    L.append(f"(vygenerováno {_dt.datetime.now():%Y-%m-%d %H:%M})")
    L.append(f"(nástroj {t.id}: {t.name}, Ø{_n(t.diameter)} mm, břit {_n(t.flute_length)} mm)")
    if material:
        L.append(f"(materiál: {material})")
    for n in notes or []:
        L.append(f"({n})")
    L.append(f"(nula obrobku G54: {zero_note})")
    L.append(f"(odhadovaná doba {format_time(estimate_time(tp, cfg))} – bez zrychlení stroje)")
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
    L.append(linear(pos[0], pos[1], max(pos[2], tp.start[2]), m.rapid_feed, True))
    L.append("M5")
    L.append("M2")
    L.append("%")
    _ = names
    return "\n".join(_safe_comment(x) for x in L) + "\n"


def estimate_time(tp: Toolpath, cfg: MachineConfig) -> float:
    """Odhad doby v sekundách: prodleva vřetena + dráhy / posuv (bez zrychlení stroje)."""
    from ..geometry.geom2d import Arc

    t = cfg.machine.spindle_dwell
    pos = tp.start
    for mv in tp.all_moves():
        if mv.kind == "arc":
            a = Arc((pos[0], pos[1]), (mv.x, mv.y), (mv.cx, mv.cy), mv.cw)
            ln = math.hypot(a.length, mv.z - pos[2])
        else:
            ln = math.dist(pos, (mv.x, mv.y, mv.z))
        f = min(mv.f or cfg.machine.rapid_feed, cfg.machine.max_feed)
        t += ln / f * 60
        pos = (mv.x, mv.y, mv.z)
    return t


def format_time(s: float) -> str:
    s = round(s)
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min {sec} s"
    return f"{sec} s"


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


def check_gcode(text: str, cfg: MachineConfig, check_axes: bool = True) -> GcodeReport:
    """Vlastní kontrola: posuvy pod limitem, konzistentní oblouky, meze os."""
    m = cfg.machine
    rep = GcodeReport(ok=True)
    pos = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    ext = {a: [math.inf, -math.inf] for a in pos}
    feed = None
    for ln, raw in enumerate(text.splitlines(), 1):
        depth = 0
        for ch in raw:
            if ch == "(":
                depth += 1
                if depth > 1:
                    rep.errors.append(f"ř. {ln}: vnořená závorka v komentáři – LinuxCNC soubor neotevře")
                    break
            elif ch == ")":
                depth = max(0, depth - 1)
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
    if check_axes and m.work_offset is None:
        for axis in m.axes:
            if axis.name not in rep.extents:
                continue
            lo, hi = rep.extents[axis.name]
            if hi - lo > axis.max - axis.min + 1e-6:
                rep.errors.append(f"Osa {axis.name}: program je dlouhý {hi - lo:g} mm, zdvih osy je jen "
                                  f"{axis.max - axis.min:g} mm.")
        rep.warnings.append("Poloha G54 na stroji není zadaná – zkontrolováno jen, že se program vejde do zdvihu "
                            "os. Při upnutí ověřte, že dráhy nevyjedou mimo stroj.")
        check_axes = False
    for axis in (m.axes if check_axes else []):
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


def project_zero(project, cfg: MachineConfig) -> tuple[float, float, float]:
    """Poloha nuly G54 v souřadnicích návrhu (polotovar leží od 0,0 a Z0 = horní plocha)."""
    from .zero import WorkZero, zero_point

    s, c = project.stock, project.cam
    try:
        r = cfg.tool(c.tool).radius
    except KeyError:
        r = 0.0
    return zero_point((0.0, s.width, 0.0, s.height, -s.thickness, 0.0), WorkZero(c.zero_xy, c.zero_z, c.zero_touch), r)


def generate_gcode(project, cfg: MachineConfig | None = None) -> tuple[str, Toolpath, GcodeReport]:
    """Vrací (G-code, dráhy v souřadnicích návrhu pro náhled, kontrola)."""
    from .zero import WorkZero, describe, shift_toolpath

    cfg = cfg or load_config()
    tp = generate_toolpath(project, cfg)
    mat = cfg.material(project.stock.material)
    c = project.cam
    zero = WorkZero(c.zero_xy, c.zero_z, c.zero_touch)
    text = to_gcode(shift_toolpath(tp, project_zero(project, cfg)), cfg, project.name,
                    f"{mat.name}, tl. {project.stock.thickness:g} mm", zero_note=describe(zero, tp.tool.diameter))
    rep = check_gcode(text, cfg)
    return text, tp, rep
