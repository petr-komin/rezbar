"""Příkazy nad modelem. GUI i AI mění projekt výhradně přes ně.

Každý příkaz umí `apply(project)`; zásobník si před provedením uloží snímek
projektu, takže undo je vždy přesné a redo jen příkaz zopakuje.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from typing import Any, Callable

from .features import FEATURE_TYPES, PART_TYPES, coerce_params, default_params
from .project import Feature, Project, Stock, CamSettings


class CommandError(Exception):
    pass


class Command:
    label = "příkaz"

    def apply(self, project: Project) -> Any:  # pragma: no cover - abstraktní
        raise NotImplementedError

    def describe(self) -> str:
        return self.label


@dataclass
class AddFeature(Command):
    ftype: str
    params: dict = field(default_factory=dict)
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    name: str = ""
    fid: str | None = None  # přidělí se při prvním provedení
    label = "Přidat prvek"

    def apply(self, project: Project) -> str:
        if self.ftype not in FEATURE_TYPES:
            raise CommandError(f"Neznámý typ prvku '{self.ftype}'. Dostupné: {', '.join(FEATURE_TYPES)}")
        params = default_params(self.ftype)
        params.update(coerce_params(self.ftype, self.params))
        if self.fid is None:
            self.fid = project.new_id(self.ftype)
        elif project.find(self.fid):
            raise CommandError(f"ID '{self.fid}' už existuje.")
        name = self.name or self.fid
        f = Feature(self.fid, self.ftype, name, float(self.x), float(self.y), float(self.rotation), params)
        _check_mesh(project, f, params.get("mesh_with"))
        project.features.append(f)
        return self.fid

    def describe(self) -> str:
        return f"Přidat {FEATURE_TYPES[self.ftype].label.lower()}"


@dataclass
class DeleteFeature(Command):
    fid: str
    label = "Smazat prvek"

    def apply(self, project: Project) -> None:
        f = project.get(self.fid)
        # kola navázaná na mazané kolo se jen odpojí
        for d in project.dependents(f.id):
            d.params["mesh_with"] = None
        project.features.remove(f)

    def describe(self) -> str:
        return f"Smazat {self.fid}"


@dataclass
class UpdateParams(Command):
    fid: str
    params: dict
    label = "Změnit parametry"

    def apply(self, project: Project) -> None:
        f = project.get(self.fid)
        params = dict(self.params)
        if "name" in params:
            f.name = str(params.pop("name"))
        new = coerce_params(f.type, params)
        if "mesh_with" in new:
            _check_mesh(project, f, new["mesh_with"])
        f.params.update(new)

    def describe(self) -> str:
        return f"Upravit {self.fid}: " + ", ".join(f"{k}={v}" for k, v in self.params.items())


@dataclass
class MoveFeature(Command):
    fid: str
    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    relative: bool = False
    label = "Přesunout prvek"

    def apply(self, project: Project) -> None:
        """Mění polohu v rozložení pro frézování (sestava soukolí se řídí mesh_angle)."""
        f = project.get(self.fid)
        cx, cy, cr = f.x, f.y, f.rotation
        f.x = (cx + (self.x or 0)) if self.relative else (cx if self.x is None else float(self.x))
        f.y = (cy + (self.y or 0)) if self.relative else (cy if self.y is None else float(self.y))
        f.rotation = (cr + (self.rotation or 0)) if self.relative else (cr if self.rotation is None else float(self.rotation))

    def describe(self) -> str:
        return f"Přesunout {self.fid}"


@dataclass
class SetStock(Command):
    values: dict
    label = "Změnit polotovar"

    def apply(self, project: Project) -> None:
        names = {f.name for f in fields(Stock)}
        for k, v in self.values.items():
            if k not in names:
                raise CommandError(f"Polotovar nemá vlastnost '{k}'. Dostupné: {', '.join(sorted(names))}")
            if k == "material":
                from ..cam.machine import MATERIALS
                if v not in MATERIALS:
                    raise CommandError(f"Neznámý materiál '{v}'. Dostupné: {', '.join(MATERIALS)}")
                setattr(project.stock, k, str(v))
            else:
                fv = float(v)
                if fv <= 0:
                    raise CommandError(f"{k} musí být kladné.")
                setattr(project.stock, k, fv)


@dataclass
class SetCam(Command):
    values: dict
    label = "Změnit nastavení CAM"

    def apply(self, project: Project) -> None:
        for f in fields(CamSettings):
            if f.name in self.values:
                typ = type(getattr(project.cam, f.name))
                v = self.values[f.name]
                setattr(project.cam, f.name, (str(v).lower() in ("1", "true", "ano")) if typ is bool and isinstance(v, str) else typ(v))
        unknown = set(self.values) - {f.name for f in fields(CamSettings)}
        if unknown:
            raise CommandError(f"Neznámé nastavení CAM: {', '.join(unknown)}")
        from ..cam.zero import WorkZero

        try:
            WorkZero(project.cam.zero_xy, project.cam.zero_z, project.cam.zero_touch)
        except ValueError as e:
            raise CommandError(str(e)) from e


@dataclass
class CreateGearPair(Command):
    """Soukolí: dvě kola se společným modulem na správné osové vzdálenosti."""

    module: float
    teeth1: int
    teeth2: int
    thickness: float | None = None
    bore1: float | None = None
    bore2: float | None = None
    x: float | None = None
    y: float | None = None
    angle: float = 0.0
    pressure_angle: float = 20.0
    ids: list = field(default_factory=list)
    label = "Vytvořit soukolí"

    def apply(self, project: Project) -> list[str]:
        common = {"module": self.module, "pressure_angle": self.pressure_angle}
        if self.thickness is not None:
            common["thickness"] = self.thickness
        p1 = dict(common, teeth=self.teeth1)
        p2 = dict(common, teeth=self.teeth2)
        if self.bore1 is not None:
            p1["bore"] = self.bore1
        if self.bore2 is not None:
            p2["bore"] = self.bore2
        m = float(self.module)
        r1 = m * (self.teeth1 + 2) / 2
        x = self.x if self.x is not None else r1 + 15
        y = self.y if self.y is not None else max(r1, m * (self.teeth2 + 2) / 2) + 15
        id1 = self.ids[0] if self.ids else None
        id2 = self.ids[1] if self.ids else None
        a = AddFeature("gear", p1, x, y, 0.0, fid=id1)
        g1 = a.apply(project)
        # pro frézování leží druhé kolo vedle prvního s mezerou, v sestavě je v záběru
        ra2 = m * (self.teeth2 + 2) / 2
        x2 = x + r1 + ra2 + 12
        b = AddFeature("gear", dict(p2, mesh_with=g1, mesh_angle=self.angle), x2, y, fid=id2)
        g2 = b.apply(project)
        self.ids = [g1, g2]
        return self.ids

    def describe(self) -> str:
        return f"Soukolí {self.teeth1}:{self.teeth2}, modul {self.module}"


def _check_mesh(project: Project, f: Feature, mate_id: str | None) -> None:
    if not mate_id:
        return
    if f.type != "gear":
        raise CommandError("Soukolí lze tvořit jen z ozubených kol.")
    mate = project.find(mate_id)
    if mate is None or mate.type != "gear":
        raise CommandError(f"Kolo '{mate_id}' neexistuje.")
    if mate_id == f.id:
        raise CommandError("Kolo nemůže být v záběru samo se sebou.")
    seen = {f.id}
    cur = mate
    while cur is not None:
        if cur.id in seen:
            raise CommandError("Navázání kol by vytvořilo cyklus.")
        seen.add(cur.id)
        nxt = cur.params.get("mesh_with")
        cur = project.find(nxt) if nxt else None


class CommandStack:
    """Historie příkazů s undo/redo. Posluchači dostanou oznámení po každé změně."""

    def __init__(self, project: Project | None = None):
        self.project = project or Project()
        self._undo: list[tuple[Command, dict]] = []
        self._redo: list[Command] = []
        self.listeners: list[Callable[[], None]] = []
        self.dirty = False

    def execute(self, cmd: Command) -> Any:
        before = self.project.to_dict()
        try:
            result = cmd.apply(self.project)
        except Exception:
            self.project = Project.from_dict(before)
            raise
        self._undo.append((cmd, before))
        self._redo.clear()
        self.dirty = True
        self._notify()
        return result

    def undo(self) -> str | None:
        if not self._undo:
            return None
        cmd, before = self._undo.pop()
        self.project = Project.from_dict(before)
        self._redo.append(cmd)
        self.dirty = True
        self._notify()
        return cmd.describe()

    def redo(self) -> str | None:
        if not self._redo:
            return None
        cmd = self._redo.pop()
        before = self.project.to_dict()
        cmd.apply(self.project)
        self._undo.append((cmd, before))
        self.dirty = True
        self._notify()
        return cmd.describe()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def reset(self, project: Project) -> None:
        self.project = project
        self._undo.clear()
        self._redo.clear()
        self.dirty = False
        self._notify()

    def _notify(self) -> None:
        for fn in list(self.listeners):
            fn()


__all__ = [
    "Command", "CommandError", "CommandStack", "AddFeature", "DeleteFeature", "UpdateParams",
    "MoveFeature", "SetStock", "SetCam", "CreateGearPair", "PART_TYPES",
]
