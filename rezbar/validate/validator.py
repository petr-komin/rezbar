"""Kontrola vyrobitelnosti na 3osé fréze s danými nástroji."""
from __future__ import annotations

import math
from dataclasses import dataclass

from shapely.geometry import box

from ..cam.machine import MachineConfig, load_config
from ..geometry.gear import GearDims
from ..geometry.shapes import feature_geometry, gear_fillet_top, stock_polygon


@dataclass
class Issue:
    level: str  # "error" | "warning" | "info"
    feature_id: str | None
    message: str

    def __str__(self) -> str:
        icon = {"error": "✖", "warning": "⚠", "info": "ℹ"}[self.level]
        where = f"[{self.feature_id}] " if self.feature_id else ""
        return f"{icon} {where}{self.message}"

    def to_dict(self) -> dict:
        return {"level": self.level, "feature": self.feature_id, "message": self.message}


def validate(project, cfg: MachineConfig | None = None) -> list[Issue]:
    cfg = cfg or load_config()
    issues: list[Issue] = []

    def add(level, fid, msg):
        issues.append(Issue(level, fid, msg))

    try:
        tool = cfg.tool(project.cam.tool)
    except KeyError as e:
        add("error", None, str(e))
        return issues
    D, r = tool.diameter, tool.radius
    st = project.stock
    m = cfg.machine
    through = st.thickness + project.cam.overcut
    mat = cfg.material(st.material)

    # stroj a nástroj
    for axis, size in (("X", st.width), ("Y", st.height)):
        try:
            a = m.axis(axis)
            if size > a.max - a.min:
                add("error", None, f"Polotovar ({size:g} mm v ose {axis}) je větší než pracovní rozsah {a.max - a.min:g} mm.")
        except KeyError:
            pass
    if tool.type != "flat":
        add("warning", None, f"Pro 2.5D obrysy je vhodná válcová fréza, vybraná je {tool.name}.")
    if through > tool.flute_length:
        add("error", None, f"Hloubka řezu {through:g} mm (polotovar + prořez) je větší než délka břitu "
                           f"{tool.flute_length:g} mm nástroje {tool.name}.")
    for name, val in (("posuv", mat.feed), ("zanoření", mat.plunge), ("přejezd", m.rapid_feed)):
        if val > m.max_feed:
            add("error", None, f"{name} {val:g} mm/min překračuje tvrdý limit stroje {m.max_feed:g} mm/min.")

    stock = stock_polygon(project)
    geoms = {}
    for f in project.features:
        try:
            geoms[f.id] = feature_geometry(project, f)
        except Exception as e:  # noqa: BLE001 - chybu předáme uživateli
            add("error", f.id, f"Geometrii nelze postavit: {e}")

    for f in project.features:
        p = f.params
        g = geoms.get(f.id)
        if f.type == "gear":
            d = GearDims(float(p["module"]), int(p["teeth"]), float(p["pressure_angle"]))
            z = int(p["teeth"])
            if z < d.undercut_limit:
                add("warning", f.id, f"{z} zubů je pod mezí podřezání (~{d.undercut_limit}); pata zubu bude zeslabená.")
            gap = d.root_gap_chord()
            if gap < D:
                add("error", f.id, f"Mezera mezi zuby u paty je {gap:.2f} mm, fréza Ø{D:g} se nevejde. "
                                   f"Zvětšete modul (prakticky modul ≥ {D:g} pro Ø{D:g} mm) nebo použijte menší frézu.")
            elif gap < D * 1.1:
                add("warning", f.id, f"Mezera u paty {gap:.2f} mm je jen o málo větší než fréza Ø{D:g}.")
            if gap >= D:
                _check_fillet(add, project, f, d, D / 2)
            if d.tip_land() < 0.3:
                add("warning", f.id, "Hlava zubu je téměř špičatá.")
            if p["bore"] > 0 and p["bore"] / 2 > d.root_radius - 2 * float(p["module"]):
                add("error", f.id, f"Díra Ø{p['bore']:g} je příliš velká vzhledem k patnímu průměru {2 * d.root_radius:.1f}.")
            if abs(float(p["thickness"]) - st.thickness) > 0.01:
                add("warning", f.id, f"Tloušťka kola {p['thickness']:g} mm ≠ tloušťka polotovaru {st.thickness:g} mm; "
                                     "kolo se vyřízne v tloušťce polotovaru.")
            if int(p["lightening_count"]) > 0:
                lr = (float(p["lightening_radius"]) or (float(p["bore"]) / 2 + d.root_radius) / 2)
                ld = float(p["lightening_diameter"])
                if lr - ld / 2 < float(p["bore"]) / 2 + 2 or lr + ld / 2 > d.root_radius - 2:
                    add("error", f.id, "Odlehčovací otvory zasahují do díry nebo do věnce kola (min. stěna 2 mm).")
            mate_id = p.get("mesh_with")
            if mate_id:
                mate = project.find(mate_id)
                if mate is None:
                    add("error", f.id, f"Partnerské kolo '{mate_id}' neexistuje.")
                elif abs(float(mate.params["module"]) - float(p["module"])) > 1e-9:
                    add("error", f.id, f"Kola v soukolí musí mít stejný modul ({p['module']:g} vs {mate.params['module']:g}).")
                elif abs(float(mate.params["pressure_angle"]) - float(p["pressure_angle"])) > 1e-9:
                    add("error", f.id, "Kola v soukolí musí mít stejný úhel záběru.")
                else:
                    z1 = int(mate.params["teeth"])
                    add("info", f.id, f"Soukolí s {mate_id}: osová vzdálenost {float(p['module']) * (z1 + z) / 2:g} mm, "
                                      f"převod {z}:{z1} ({z / z1:.3f}).")
        if f.type == "plate" and abs(float(p["thickness"]) - st.thickness) > 0.01:
            add("warning", f.id, f"Tloušťka dílu {p['thickness']:g} mm ≠ tloušťka polotovaru {st.thickness:g} mm.")
        if f.type == "hole":
            if p["diameter"] < D - 0.01:
                add("error", f.id, f"Díra Ø{p['diameter']:g} je menší než fréza Ø{D:g}.")
            if p["depth"] > st.thickness:
                add("warning", f.id, "Hloubka díry je větší než polotovar – bude průchozí.")
        if f.type == "pocket":
            if min(p["width"], p["height"]) < D:
                add("error", f.id, f"Kapsa je užší než fréza Ø{D:g}.")
            if p["corner_radius"] < r - 1e-6:
                add("warning", f.id, f"Vnitřní rohy R{p['corner_radius']:g} budou zaoblené na poloměr frézy R{r:g}.")
            if p["depth"] > st.thickness:
                add("error", f.id, "Kapsa je hlubší než polotovar.")
            if 0 < p["depth"] and p["depth"] > tool.flute_length:
                add("error", f.id, "Kapsa je hlubší než délka břitu.")
        if g is not None:
            for c in g.holes:
                if c.d < D - 0.01 and f.type != "hole":
                    add("error", f.id, f"Otvor Ø{c.d:g} je menší než fréza Ø{D:g}.")
            fp = g.footprint()
            margin = r + 0.5
            if not fp.is_empty and not stock.buffer(-margin).contains(fp):
                add("error", f.id, "Prvek leží mimo polotovar nebo příliš u okraje (fréza by vyjela ven).")
            elif g.outline is not None and not stock.buffer(-2 * D).contains(fp):
                add("warning", f.id, f"Díl je blíž než {2 * D:g} mm k okraji polotovaru.")
            if g.outline is not None:
                # vnitřní rohy, kam fréza nedosáhne (obecná kontrola morfologickým otevřením)
                poly = g.outline.polygon
                opened = poly.buffer(r, quad_segs=16).buffer(-r, quad_segs=16)
                missed = opened.difference(poly).area
                if f.type != "gear" and missed > 0.05 * poly.length:
                    add("warning", f.id, "Obrys má vnitřní rohy nebo zúžení, kam fréza nedosáhne.")

    # vzájemné kolize dílů
    parts = [(fid, g) for fid, g in geoms.items() if g.outline is not None]
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            (a, ga), (b, gb) = parts[i], parts[j]
            dmin = ga.outline.polygon.distance(gb.outline.polygon)
            if dmin < D + 0.5:
                add("error", b, f"Díl {b} je k dílu {a} blíž ({dmin:.1f} mm), než je potřeba pro frézu Ø{D:g}.")
            elif dmin < 2 * D:
                add("warning", b, f"Díly {a} a {b} jsou blízko sebe ({dmin:.1f} mm).")
    return issues


def has_errors(issues: list[Issue]) -> bool:
    return any(i.level == "error" for i in issues)


def active_start_radius(d: GearDims, mate: GearDims | None) -> float:
    """Poloměr, kde na boku zubu začíná záběr (s partnerem, bez něj s hřebenem)."""
    a = d.alpha
    if mate is None:
        s = d.pitch_radius * math.sin(a) - d.addendum_coef * d.module / math.sin(a)
    else:
        cd = d.pitch_radius + mate.pitch_radius
        s = cd * math.sin(a) - math.sqrt(max(0.0, mate.tip_radius ** 2 - mate.base_radius ** 2))
    return math.hypot(d.base_radius, max(0.0, s))


def _check_fillet(add, project, f, d: GearDims, tool_r: float) -> None:
    """Kulatá fréza nechá v patě zubu zaoblení R = poloměr frézy. Nesmí sahat do činné části boku."""
    p = f.params
    top = gear_fillet_top(d.module, d.teeth, d.pressure_angle_deg, tool_r)
    if top <= 0:
        return
    mates = []
    if p.get("mesh_with") and (m := project.find(p["mesh_with"])) is not None:
        mates.append(m)
    mates += [g for g in project.features if g.type == "gear" and g.params.get("mesh_with") == f.id]
    dims = [GearDims(float(m.params["module"]), int(m.params["teeth"]), float(m.params["pressure_angle"]))
            for m in mates] or [None]
    for md, m in zip(dims, mates or [None]):
        rs = active_start_radius(d, md)
        if top > rs + 0.01:
            who = f"s kolem {m.id}" if m is not None else "s hřebenem (kolo nemá partnera)"
            add("warning", f.id, f"Fréza Ø{2 * tool_r:g} nechá v patě zubu zaoblení R{tool_r:g} až do průměru "
                                 f"{2 * top:.2f} mm, ale záběr {who} začíná už na průměru {2 * rs:.2f} mm – "
                                 "zuby se o zaoblení budou zadírat. Použijte menší frézu nebo větší modul.")
