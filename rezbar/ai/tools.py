"""Nástroje pro AI. Každý jen volá příkazy modelu – AI nikdy nepíše G-code ani geometrii.

Funkce jsou synchronní a čisté (testovatelné bez sítě); vrstva agent.py je
obalí do MCP nástrojů Agent SDK a spouští je v hlavním vlákně GUI.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from ..cam.machine import MachineConfig
from ..model import commands as C
from ..model.features import FEATURE_TYPES
from ..validate.validator import validate


class ToolContext:
    def __init__(self, stack: C.CommandStack, cfg: MachineConfig, select: Callable[[str | None], None] | None = None):
        self.stack = stack
        self.cfg = cfg
        self.select = select or (lambda _fid: None)


def _issues(ctx: ToolContext) -> list[dict]:
    return [i.to_dict() for i in validate(ctx.stack.project, ctx.cfg) if i.level != "info"]


def _run(ctx: ToolContext, cmd: C.Command) -> dict:
    try:
        res = ctx.stack.execute(cmd)
    except Exception as e:  # noqa: BLE001 - chybu vracíme modelu
        return {"ok": False, "error": str(e)}
    return {"ok": True, "result": res, "validation": _issues(ctx)}


def _clean(d: dict | None) -> dict:
    return {k: v for k, v in (d or {}).items() if v is not None}


def get_project(ctx: ToolContext, args: dict) -> dict:
    return {"project": ctx.stack.project.summary(), "validation": _issues(ctx)}


def add_feature(ctx: ToolContext, args: dict) -> dict:
    out = _run(ctx, C.AddFeature(args["type"], _clean(args.get("params")), float(args.get("x", 0)),
                                 float(args.get("y", 0)), float(args.get("rotation", 0)), args.get("name", "")))
    if out["ok"]:
        ctx.select(out["result"])
    return out


def create_gear_pair(ctx: ToolContext, args: dict) -> dict:
    a = _clean(args)
    out = _run(ctx, C.CreateGearPair(
        module=float(a["module"]), teeth1=int(a["teeth1"]), teeth2=int(a["teeth2"]),
        thickness=a.get("thickness"), bore1=a.get("bore1"), bore2=a.get("bore2"),
        x=a.get("x"), y=a.get("y"), angle=float(a.get("angle", 0.0)),
        pressure_angle=float(a.get("pressure_angle", 20.0))))
    if out["ok"]:
        ctx.select(out["result"][1])
        z1, z2 = int(a["teeth1"]), int(a["teeth2"])
        out["center_distance"] = float(a["module"]) * (z1 + z2) / 2
        out["ratio"] = f"{z2}:{z1} = {z2 / z1:.3f}"
    return out


def update_params(ctx: ToolContext, args: dict) -> dict:
    out = _run(ctx, C.UpdateParams(args["id"], dict(args.get("params") or {})))
    if out["ok"]:
        ctx.select(args["id"])
    return out


def move_feature(ctx: ToolContext, args: dict) -> dict:
    return _run(ctx, C.MoveFeature(args["id"], args.get("x"), args.get("y"), args.get("rotation"),
                                   bool(args.get("relative", False))))


def delete_feature(ctx: ToolContext, args: dict) -> dict:
    out = _run(ctx, C.DeleteFeature(args["id"]))
    if out["ok"]:
        ctx.select(None)
    return out


def set_stock(ctx: ToolContext, args: dict) -> dict:
    return _run(ctx, C.SetStock(_clean(args)))


def set_cam(ctx: ToolContext, args: dict) -> dict:
    return _run(ctx, C.SetCam(_clean(args)))


def validate_project(ctx: ToolContext, args: dict) -> dict:
    return {"issues": [i.to_dict() for i in validate(ctx.stack.project, ctx.cfg)]}


def undo(ctx: ToolContext, args: dict) -> dict:
    return {"undone": ctx.stack.undo()}


def redo(ctx: ToolContext, args: dict) -> dict:
    return {"redone": ctx.stack.redo()}


def select_feature(ctx: ToolContext, args: dict) -> dict:
    fid = args.get("id")
    if fid and not ctx.stack.project.find(fid):
        return {"ok": False, "error": f"Prvek {fid} neexistuje."}
    ctx.select(fid)
    return {"ok": True}


_num = {"type": "number"}
_params_obj = {"type": "object", "description": "Parametry prvku podle katalogu typů (jen měněné).",
               "additionalProperties": True}

TOOLS: list[dict[str, Any]] = [
    dict(name="get_project", fn=get_project, description="Vrátí celý projekt (polotovar, prvky, vypočtené údaje) a výsledky validace.",
         schema={"type": "object", "properties": {}}),
    dict(name="add_feature", fn=add_feature,
         description="Přidá prvek (gear, hole, pocket, plate) na pozici x,y (mm, rozložení pro frézování). Vrací jeho ID.",
         schema={"type": "object", "properties": {
             "type": {"type": "string", "enum": list(FEATURE_TYPES)}, "params": _params_obj,
             "x": _num, "y": _num, "rotation": _num, "name": {"type": "string"}}, "required": ["type"]}),
    dict(name="create_gear_pair", fn=create_gear_pair,
         description="Vytvoří soukolí dvou kol se společným modulem. Druhé kolo je v sestavě na osové vzdálenosti "
                     "m·(z1+z2)/2 ve směru `angle` (°) od prvního, pro frézování leží vedle. Převod = teeth2/teeth1.",
         schema={"type": "object", "properties": {
             "module": _num, "teeth1": {"type": "integer"}, "teeth2": {"type": "integer"},
             "thickness": _num, "bore1": _num, "bore2": _num, "x": _num, "y": _num, "angle": _num,
             "pressure_angle": _num}, "required": ["module", "teeth1", "teeth2"]}),
    dict(name="update_params", fn=update_params,
         description="Změní parametry prvku (např. {\"teeth\": 24}). Klíč 'name' přejmenuje prvek.",
         schema={"type": "object", "properties": {"id": {"type": "string"}, "params": _params_obj},
                 "required": ["id", "params"]}),
    dict(name="move_feature", fn=move_feature,
         description="Přesune/otočí prvek v rozložení pro frézování. relative=true posune o zadané hodnoty.",
         schema={"type": "object", "properties": {"id": {"type": "string"}, "x": _num, "y": _num,
                                                  "rotation": _num, "relative": {"type": "boolean"}},
                 "required": ["id"]}),
    dict(name="delete_feature", fn=delete_feature, description="Smaže prvek.",
         schema={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}),
    dict(name="set_stock", fn=set_stock,
         description="Nastaví polotovar: width (X), height (Y), thickness (Z) v mm, material (soft|plywood|hard).",
         schema={"type": "object", "properties": {"width": _num, "height": _num, "thickness": _num,
                                                  "material": {"type": "string", "enum": ["soft", "plywood", "hard"]}}}),
    dict(name="set_cam", fn=set_cam,
         description="Nastavení obrábění: tool (T1..), allowance, spring_pass, tabs, tab_count, tab_width, tab_height, "
                     "overcut. Nula obrobku G54 (obsluha ji nastavuje ručně na stroji): zero_xy = bod na polotovaru "
                     "LF/CF/RF (přední hrana: levý roh/střed/pravý roh), LC/CC/RC (střední řada, CC = střed), "
                     "LB/CB/RB (zadní hrana); zero_z = top (horní plocha) | bottom (spodní plocha); "
                     "zero_touch = true, když se nula hledá dotykem boku frézy na hranu.",
         schema={"type": "object", "properties": {"tool": {"type": "string"}, "allowance": _num,
                                                  "spring_pass": {"type": "boolean"}, "tabs": {"type": "boolean"},
                                                  "tab_count": {"type": "integer"}, "tab_width": _num,
                                                  "tab_height": _num, "overcut": _num,
                                                  "zero_xy": {"type": "string", "enum": ["LF", "CF", "RF", "LC", "CC",
                                                                                         "RC", "LB", "CB", "RB"]},
                                                  "zero_z": {"type": "string", "enum": ["top", "bottom"]},
                                                  "zero_touch": {"type": "boolean"}}}),
    dict(name="validate", fn=validate_project, description="Zkontroluje vyrobitelnost projektu.",
         schema={"type": "object", "properties": {}}),
    dict(name="undo", fn=undo, description="Vrátí poslední změnu.", schema={"type": "object", "properties": {}}),
    dict(name="redo", fn=redo, description="Zopakuje vrácenou změnu.", schema={"type": "object", "properties": {}}),
    dict(name="select_feature", fn=select_feature, description="Vybere prvek v GUI (zvýrazní ho).",
         schema={"type": "object", "properties": {"id": {"type": "string"}}}),
]


def catalog_text() -> str:
    lines = []
    for t in FEATURE_TYPES.values():
        lines.append(f"- {t.key} ({t.label}): {t.description}")
        for p in t.params:
            rng = ""
            if p.min is not None or p.max is not None:
                rng = f" [{p.min}…{p.max}]"
            lines.append(f"    {p.name}: {p.kind}, výchozí {p.default}{' ' + p.unit if p.unit else ''}{rng}"
                         f"{' – ' + p.help if p.help else ''}")
    return "\n".join(lines)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
