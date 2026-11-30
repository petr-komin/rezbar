"""Model projektu: polotovar + seznam prvků s parametry. Uložení do JSON."""
from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .features import FEATURE_TYPES, default_params

PROJECT_VERSION = 1


@dataclass
class Stock:
    width: float = 300.0  # X
    height: float = 200.0  # Y
    thickness: float = 12.0  # Z
    material: str = "soft"  # klíč do knihovny materiálů


@dataclass
class CamSettings:
    tool: str = "T1"
    allowance: float = 0.3  # přídavek pro dokončení
    spring_pass: bool = False
    overcut: float = 0.3  # prořez pod spodní plochu polotovaru
    tabs: bool = True
    tab_count: int = 0  # 0 = automaticky podle obvodu
    tab_width: float = 4.0
    tab_height: float = 1.5
    finish_feed_factor: float = 0.8
    # nula obrobku G54 – viz rezbar/cam/zero.py
    zero_xy: str = "LF"  # LF = levý přední roh, CC = střed, …
    zero_z: str = "top"  # top = horní plocha, bottom = spodní plocha
    zero_touch: bool = False  # nula dotykem boku frézy na hranu (osa o poloměr frézy vedle)


@dataclass
class Feature:
    id: str
    type: str
    name: str = ""
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0  # stupně
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Feature":
        f = Feature(**{k: d[k] for k in ("id", "type") }, name=d.get("name", ""),
                    x=float(d.get("x", 0)), y=float(d.get("y", 0)),
                    rotation=float(d.get("rotation", 0)), params=dict(d.get("params", {})))
        merged = default_params(f.type)
        merged.update(f.params)
        f.params = merged
        return f


@dataclass
class Project:
    name: str = "Nový projekt"
    stock: Stock = field(default_factory=Stock)
    cam: CamSettings = field(default_factory=CamSettings)
    features: list[Feature] = field(default_factory=list)

    # ------------------------------------------------------------ přístup
    def get(self, fid: str) -> Feature:
        for f in self.features:
            if f.id == fid:
                return f
        raise KeyError(f"Prvek '{fid}' neexistuje.")

    def find(self, fid: str) -> Feature | None:
        try:
            return self.get(fid)
        except KeyError:
            return None

    def index_of(self, fid: str) -> int:
        for i, f in enumerate(self.features):
            if f.id == fid:
                return i
        raise KeyError(fid)

    def new_id(self, ftype: str) -> str:
        prefix = FEATURE_TYPES[ftype].id_prefix
        used = {f.id for f in self.features}
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def placement(self, f: Feature, assembly: bool = False) -> tuple[float, float, float]:
        """Poloha prvku (x, y, natočení°).

        Výchozí je rozložení pro frézování (vlastní souřadnice prvku). Se
        `assembly=True` se kolo v soukolí umístí k partnerovi na osovou
        vzdálenost a natočí tak, aby zuby zapadly (náhled sestavy).
        """
        from ..geometry.gear import center_distance, mesh_rotation
        import math

        mate_id = f.params.get("mesh_with") if (assembly and f.type == "gear") else None
        if mate_id:
            mate = self.find(mate_id)
            if mate is not None and mate.type == "gear" and mate.params.get("mesh_with") != f.id:
                mx, my, mr = self.placement(mate, True)
                m = float(f.params["module"])
                a = center_distance(m, int(mate.params["teeth"]), int(f.params["teeth"]))
                ang = float(f.params.get("mesh_angle", 0.0))
                x = mx + a * math.cos(math.radians(ang))
                y = my + a * math.sin(math.radians(ang))
                rot = mesh_rotation(int(mate.params["teeth"]), int(f.params["teeth"]), mr, ang)
                return x, y, rot
        return f.x, f.y, f.rotation

    def dependents(self, fid: str) -> list[Feature]:
        return [f for f in self.features if f.params.get("mesh_with") == fid]

    # ------------------------------------------------------------ JSON
    def to_dict(self) -> dict:
        return {
            "version": PROJECT_VERSION,
            "name": self.name,
            "stock": asdict(self.stock),
            "cam": asdict(self.cam),
            "features": [f.to_dict() for f in self.features],
        }

    @staticmethod
    def from_dict(d: dict) -> "Project":
        p = Project(name=d.get("name", "Projekt"))
        p.stock = Stock(**d.get("stock", {}))
        p.cam = CamSettings(**d.get("cam", {}))
        p.features = [Feature.from_dict(fd) for fd in d.get("features", [])]
        return p

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def load(path: str | Path) -> "Project":
        return Project.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def clone(self) -> "Project":
        return copy.deepcopy(self)

    def summary(self) -> dict:
        """Stručný popis pro AI a GUI."""
        out = self.to_dict()
        for fd in out["features"]:
            f = self.get(fd["id"])
            if f.params.get("mesh_with"):
                x, y, r = self.placement(f, True)
                fd["v_sestave"] = {"x": round(x, 3), "y": round(y, 3), "rotation": round(r, 3)}
            ft = FEATURE_TYPES[f.type]
            if ft.info:
                fd["info"] = ft.info(f, self)
        return out
