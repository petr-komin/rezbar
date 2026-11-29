"""Evolventní ozubení – čistá matematika bez závislosti na GUI a CadQuery."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def inv(a: float) -> float:
    """Evolventní funkce inv(α) = tan α − α."""
    return math.tan(a) - a


@dataclass(frozen=True)
class GearDims:
    module: float
    teeth: int
    pressure_angle_deg: float = 20.0
    addendum_coef: float = 1.0
    dedendum_coef: float = 1.25

    @property
    def alpha(self) -> float:
        return math.radians(self.pressure_angle_deg)

    @property
    def pitch_radius(self) -> float:
        return self.module * self.teeth / 2

    @property
    def base_radius(self) -> float:
        return self.pitch_radius * math.cos(self.alpha)

    @property
    def tip_radius(self) -> float:
        return self.pitch_radius + self.addendum_coef * self.module

    @property
    def root_radius(self) -> float:
        return self.pitch_radius - self.dedendum_coef * self.module

    def half_tooth_angle(self, r: float) -> float:
        """Polovina úhlové tloušťky zubu na poloměru r (pod základní kružnicí radiální bok)."""
        rb = self.base_radius
        psi_p = math.pi / (2 * self.teeth)
        r_eff = max(r, rb)
        a_r = math.acos(min(1.0, rb / r_eff))
        return psi_p + inv(self.alpha) - inv(a_r)

    def root_gap_chord(self) -> float:
        """Šířka mezery mezi zuby na patní kružnici (tětiva) – musí projít fréza."""
        rf = self.root_radius
        gap = 2 * math.pi / self.teeth - 2 * self.half_tooth_angle(rf)
        return 2 * rf * math.sin(gap / 2)

    def tip_land(self) -> float:
        """Šířka hlavy zubu (tětiva); ≤ 0 znamená špičatý zub."""
        return 2 * self.tip_radius * math.sin(self.half_tooth_angle(self.tip_radius))

    @property
    def undercut_limit(self) -> int:
        return math.ceil(2 * self.addendum_coef / math.sin(self.alpha) ** 2)


def center_distance(module: float, z1: int, z2: int) -> float:
    return module * (z1 + z2) / 2


def gear_outline(d: GearDims, flank_pts: int = 28, arc_step_deg: float = 1.0) -> np.ndarray:
    """Obrys kola jako uzavřený polygon (CCW, bez opakování prvního bodu).

    Zub 0 má osu v úhlu 0. Bok = radiální úsečka od paty k základní kružnici
    (je-li pata pod ní) + evolventa až k hlavové kružnici.
    """
    z = d.teeth
    rb, ra, rf = d.base_radius, d.tip_radius, d.root_radius
    if rf <= 0:
        raise ValueError("Příliš málo zubů – patní kružnice vychází záporná.")
    pitch = 2 * math.pi / z
    r_inv0 = max(rb, rf)
    # hustší vzorkování u základní kružnice, kde se evolventa nejvíc křiví
    t = np.linspace(0.0, 1.0, flank_pts) ** 1.6
    radii = list(r_inv0 + (ra - r_inv0) * t)
    if rf < rb:
        radii = [rf] + radii
    psi = [d.half_tooth_angle(r) for r in radii]
    psi_a = psi[-1]
    if psi_a <= 0:
        raise ValueError("Zub vychází špičatý – zmenšete výšku hlavy nebo změňte parametry.")

    def polar(r, a):
        return (r * math.cos(a), r * math.sin(a))

    def arc_pts(r, a0, a1):
        n = max(2, int(math.ceil(abs(a1 - a0) / math.radians(arc_step_deg))) + 1)
        return [polar(r, a) for a in np.linspace(a0, a1, n)]

    pts: list[tuple[float, float]] = []
    for k in range(z):
        c = k * pitch
        # pravý bok (menší úhel) od paty k hlavě
        flank_r = [polar(r, c - p) for r, p in zip(radii, psi)]
        flank_l = [polar(r, c + p) for r, p in zip(reversed(radii), reversed(psi))]
        tip = arc_pts(ra, c - psi_a, c + psi_a)[1:-1]
        root = arc_pts(rf, c + psi[0], c + pitch - psi[0])[1:-1]
        pts.extend(flank_r)
        pts.extend(tip)
        pts.extend(flank_l)
        pts.extend(root)
    return np.array(pts)


def mesh_rotation(z1: int, z2: int, rot1_deg: float, direction_deg: float) -> float:
    """Natočení druhého kola (°) tak, aby zub zapadl do mezery prvního.

    Kolo 1 je natočené o rot1, kolo 2 leží ve směru `direction` od kola 1.
    """
    th = math.radians(direction_deg)
    p1 = math.radians(rot1_deg)
    phi2 = th + math.pi - math.pi / z2 - (p1 - th) * z1 / z2
    return math.degrees(phi2)
