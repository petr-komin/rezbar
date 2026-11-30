"""Profil stroje, tabulka nástrojů a knihovna řezných podmínek.

Výchozí hodnoty odpovídají ověřeným hodnotám ze zadání. Uživatel je může
přepsat v ~/.config/rezbar/machine.json (stejná struktura jako to_dict()).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("REZBAR_CONFIG", Path.home() / ".config" / "rezbar" / "machine.json"))


@dataclass
class Axis:
    name: str
    min: float
    max: float


@dataclass
class MachineProfile:
    name: str = "Vlastní 3osá fréza"
    # osy nejsou natvrdo tři – post-processor projde seznam
    axes: list[Axis] = field(default_factory=lambda: [
        Axis("X", 0.0, 800.0),
        Axis("Y", 0.0, 400.0),
        Axis("Z", -120.0, 0.0),  # Z rozsah pod nulou stroje; doplnit přesně
    ])
    # poloha nuly obrobku (G54) ve strojních souřadnicích, např. {"X": 120, "Y": 50, "Z": -35}.
    # None = neznámá: nula se nastavuje ručně podle upnutí, kontroluje se jen, že se program
    # celým rozměrem vejde do zdvihu os.
    work_offset: dict | None = None
    max_feed: float = 1000.0  # TVRDÝ limit, platí i pro přejezdy
    rapid_feed: float = 800.0  # přejezdy (G0 se nahrazují G1 s tímto posuvem)
    rapid_as_g1: bool = True
    safe_z: float = 10.0  # bezpečná výška pro přejezdy nad obrobkem
    clearance: float = 2.0  # výška nad povrchem pro přejezd mezi průchody
    spindle_rpm: float = 18000.0  # jen informativní, vřeteno jede vždy naplno
    spindle_dwell: float = 5.0  # s – prodleva po M3 před prvním řezem
    g64_p: float = 0.02  # tolerance plynulosti
    emit_tool_change: bool = False
    units: str = "mm"

    def axis(self, name: str) -> Axis:
        for a in self.axes:
            if a.name == name:
                return a
        raise KeyError(name)


@dataclass
class Tool:
    id: str
    name: str
    type: str  # "flat" | "ball" | "vbit"
    diameter: float
    flute_length: float
    angle: float = 0.0  # V-fréza: vrcholový úhel

    @property
    def radius(self) -> float:
        return self.diameter / 2


@dataclass
class Material:
    key: str
    name: str
    feed: float  # mm/min hrubování
    plunge: float  # mm/min zanořování
    stepdown_factor: float  # hloubka záběru = faktor × průměr frézy


DEFAULT_TOOLS = [
    Tool("T1", "Válcová 3 mm", "flat", 3.0, 15.0),
    Tool("T2", "Válcová 6 mm", "flat", 6.0, 22.0),
    Tool("T3", "Kulová 3 mm", "ball", 3.0, 12.0),
    Tool("T4", "V-fréza 60°", "vbit", 6.0, 6.0, 60.0),
]

MATERIALS: dict[str, Material] = {
    "soft": Material("soft", "Měkké dřevo (smrk, borovice, lípa)", 375.0, 150.0, 0.5),
    "plywood": Material("plywood", "Překližka", 350.0, 120.0, 0.4),
    "hard": Material("hard", "Tvrdé dřevo (dub, jasan, buk)", 250.0, 100.0, 0.3),
}


@dataclass
class MachineConfig:
    machine: MachineProfile = field(default_factory=MachineProfile)
    tools: list[Tool] = field(default_factory=lambda: list(DEFAULT_TOOLS))
    materials: dict[str, Material] = field(default_factory=lambda: dict(MATERIALS))

    def tool(self, tid: str) -> Tool:
        for t in self.tools:
            if t.id == tid:
                return t
        raise KeyError(f"Nástroj {tid} není v tabulce.")

    def material(self, key: str) -> Material:
        return self.materials.get(key) or self.materials["soft"]

    def to_dict(self) -> dict:
        return {
            "machine": asdict(self.machine),
            "tools": [asdict(t) for t in self.tools],
            "materials": {k: asdict(m) for k, m in self.materials.items()},
        }

    @staticmethod
    def from_dict(d: dict) -> "MachineConfig":
        cfg = MachineConfig()
        if "machine" in d:
            md = dict(d["machine"])
            if "axes" in md:
                md["axes"] = [Axis(**a) for a in md["axes"]]
            cfg.machine = MachineProfile(**md)
        if "tools" in d:
            cfg.tools = [Tool(**t) for t in d["tools"]]
        if "materials" in d:
            cfg.materials = {k: Material(**m) for k, m in d["materials"].items()}
        cfg.clamp()
        return cfg

    def clamp(self) -> None:
        """Žádný posuv nesmí překročit tvrdý limit stroje."""
        m = self.machine
        m.rapid_feed = min(m.rapid_feed, m.max_feed)
        for mat in self.materials.values():
            mat.feed = min(mat.feed, m.max_feed)
            mat.plunge = min(mat.plunge, m.max_feed)


def load_config(path: Path | None = None) -> MachineConfig:
    p = path or CONFIG_PATH
    if p.exists():
        return MachineConfig.from_dict(json.loads(p.read_text(encoding="utf-8")))
    return MachineConfig()


def save_config(cfg: MachineConfig, path: Path | None = None) -> None:
    p = path or CONFIG_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
