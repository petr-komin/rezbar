"""Typy prvků a popis jejich parametrů (sdílí GUI inspektor, AI i validátor)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class ParamSpec:
    name: str
    label: str
    kind: str  # "float" | "int" | "bool" | "ref"
    default: Any
    min: float | None = None
    max: float | None = None
    unit: str = ""
    help: str = ""
    advanced: bool = False

    def coerce(self, value: Any) -> Any:
        if self.kind == "float":
            v = float(value)
        elif self.kind == "int":
            v = int(round(float(value)))
        elif self.kind == "bool":
            if isinstance(value, str):
                v = value.strip().lower() in ("1", "true", "ano", "yes")
            else:
                v = bool(value)
            return v
        else:
            return value if value not in ("", None) else None
        if self.min is not None and v < self.min:
            raise ValueError(f"{self.label}: hodnota {v} je menší než minimum {self.min}")
        if self.max is not None and v > self.max:
            raise ValueError(f"{self.label}: hodnota {v} je větší než maximum {self.max}")
        return v


@dataclass(frozen=True)
class FeatureType:
    key: str
    label: str
    id_prefix: str
    params: tuple[ParamSpec, ...]
    description: str = ""
    info: Callable | None = field(default=None, compare=False)

    def spec(self, name: str) -> ParamSpec:
        for p in self.params:
            if p.name == name:
                return p
        raise KeyError(f"Prvek typu {self.key} nemá parametr '{name}'.")


def _gear_info(f, project) -> dict:
    from ..geometry.gear import GearDims

    d = GearDims(float(f.params["module"]), int(f.params["teeth"]), float(f.params["pressure_angle"]))
    info = {
        "roztečný_průměr": round(2 * d.pitch_radius, 3),
        "hlavový_průměr": round(2 * d.tip_radius, 3),
        "patní_průměr": round(2 * d.root_radius, 3),
        "mezera_u_paty": round(d.root_gap_chord(), 3),
    }
    mate_id = f.params.get("mesh_with")
    if mate_id and (mate := project.find(mate_id)) is not None:
        z1, z2 = int(mate.params["teeth"]), int(f.params["teeth"])
        info["soukolí_s"] = mate_id
        info["osová_vzdálenost"] = round(float(f.params["module"]) * (z1 + z2) / 2, 3)
        info["převodový_poměr"] = f"{z2}:{z1} = {z2 / z1:.3f}"
    return info


GEAR = FeatureType(
    key="gear",
    label="Ozubené kolo",
    id_prefix="kolo",
    description="Čelní kolo s evolventním ozubením, vyřezané z polotovaru.",
    info=_gear_info,
    params=(
        ParamSpec("module", "Modul", "float", 4.0, 0.5, 20, "mm", "Velikost zubu; obě kola v soukolí musí mít stejný."),
        ParamSpec("teeth", "Počet zubů", "int", 20, 6, 300, "", "Pod cca 17 zubů hrozí podřezání."),
        ParamSpec("pressure_angle", "Úhel záběru", "float", 20.0, 14.5, 30, "°", advanced=True),
        ParamSpec("thickness", "Tloušťka", "float", 12.0, 1, 100, "mm", "Mělo by odpovídat tloušťce polotovaru."),
        ParamSpec("bore", "Díra pro hřídel", "float", 8.0, 0, 200, "mm", "0 = bez díry."),
        ParamSpec("lightening_count", "Odlehčovací otvory", "int", 0, 0, 12, "ks"),
        ParamSpec("lightening_diameter", "Průměr odlehčení", "float", 10.0, 0, 200, "mm"),
        ParamSpec("lightening_radius", "Poloměr roztečné kružnice otvorů", "float", 0.0, 0, 500, "mm",
                  "0 = automaticky mezi dírou a patou zubů.", advanced=True),
        ParamSpec("mesh_with", "V záběru s", "ref", None, help="ID kola, se kterým tvoří soukolí; poloha se dopočítá."),
        ParamSpec("mesh_angle", "Směr od partnera", "float", 0.0, -360, 360, "°",
                  "Směr od středu partnerského kola k tomuto kolu."),
    ),
)

HOLE = FeatureType(
    key="hole",
    label="Díra",
    id_prefix="dira",
    description="Průchozí kruhová díra (do dílu nebo polotovaru).",
    params=(
        ParamSpec("diameter", "Průměr", "float", 8.0, 0.5, 500, "mm"),
        ParamSpec("depth", "Hloubka", "float", 0.0, 0, 200, "mm", "0 = průchozí."),
    ),
)

POCKET = FeatureType(
    key="pocket",
    label="Kapsa",
    id_prefix="kapsa",
    description="Obdélníková kapsa do dané hloubky (nebo průchozí výřez).",
    params=(
        ParamSpec("width", "Šířka", "float", 40.0, 1, 2000, "mm"),
        ParamSpec("height", "Výška", "float", 20.0, 1, 2000, "mm"),
        ParamSpec("corner_radius", "Zaoblení rohů", "float", 2.0, 0, 500, "mm",
                  "Menší než poloměr frézy nejde vyrobit."),
        ParamSpec("depth", "Hloubka", "float", 3.0, 0, 200, "mm", "0 = průchozí výřez."),
    ),
)

PLATE = FeatureType(
    key="plate",
    label="Deska / páka",
    id_prefix="deska",
    description="Obdélníkový vyřezávaný díl se zaoblenými rohy (páka, rámeček).",
    params=(
        ParamSpec("width", "Šířka", "float", 80.0, 1, 2000, "mm"),
        ParamSpec("height", "Výška", "float", 20.0, 1, 2000, "mm"),
        ParamSpec("corner_radius", "Zaoblení rohů", "float", 5.0, 0, 500, "mm"),
        ParamSpec("thickness", "Tloušťka", "float", 12.0, 1, 100, "mm"),
    ),
)

FEATURE_TYPES: dict[str, FeatureType] = {t.key: t for t in (GEAR, HOLE, POCKET, PLATE)}

# díly vyřezávané celé z polotovaru (mají vnější obrys)
PART_TYPES = {"gear", "plate"}


def default_params(ftype: str) -> dict:
    if ftype not in FEATURE_TYPES:
        raise KeyError(f"Neznámý typ prvku '{ftype}'. Dostupné: {', '.join(FEATURE_TYPES)}")
    return {p.name: p.default for p in FEATURE_TYPES[ftype].params}


def coerce_params(ftype: str, params: dict) -> dict:
    t = FEATURE_TYPES[ftype]
    return {k: t.spec(k).coerce(v) for k, v in params.items()}
