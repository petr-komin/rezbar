"""2D primitivy: úsečky, oblouky, dráhy a prokládání bodů oblouky.

Všechny délky v mm, úhly v radiánech. Oblouky se drží jako skutečné oblouky,
aby CAM mohl psát G2/G3 a CadQuery stavět přesné hrany.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

import numpy as np

Point = tuple[float, float]
TWO_PI = 2 * math.pi


def _pt(p) -> Point:
    return (float(p[0]), float(p[1]))


def dist(a: Point, b: Point) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


@dataclass(frozen=True)
class Line:
    p0: Point
    p1: Point

    @property
    def length(self) -> float:
        return dist(self.p0, self.p1)

    def point_at(self, s: float) -> Point:
        L = self.length
        t = 0.0 if L == 0 else s / L
        return (self.p0[0] + (self.p1[0] - self.p0[0]) * t, self.p0[1] + (self.p1[1] - self.p0[1]) * t)

    def tangent_at(self, s: float) -> Point:
        L = self.length or 1.0
        return ((self.p1[0] - self.p0[0]) / L, (self.p1[1] - self.p0[1]) / L)

    def split(self, s: float) -> tuple["Line", "Line"]:
        m = self.point_at(s)
        return Line(self.p0, m), Line(m, self.p1)

    def reversed(self) -> "Line":
        return Line(self.p1, self.p0)

    def sample(self, max_step: float = 1.0) -> list[Point]:
        return [self.p0, self.p1]

    def transformed(self, fn) -> "Line":
        return Line(fn(self.p0), fn(self.p1))


@dataclass(frozen=True)
class Arc:
    """Oblouk z p0 do p1 se středem c; cw=True znamená ve směru hodin (G2)."""

    p0: Point
    p1: Point
    c: Point
    cw: bool

    @property
    def radius(self) -> float:
        return dist(self.c, self.p0)

    @property
    def a0(self) -> float:
        return math.atan2(self.p0[1] - self.c[1], self.p0[0] - self.c[0])

    @property
    def sweep(self) -> float:
        """Znaménkový úhel oblouku (CCW kladný). Shodné body = celá kružnice."""
        a1 = math.atan2(self.p1[1] - self.c[1], self.p1[0] - self.c[0])
        if self.cw:
            s = -((self.a0 - a1) % TWO_PI)
            return -TWO_PI if abs(s) < 1e-12 else s
        s = (a1 - self.a0) % TWO_PI
        return TWO_PI if abs(s) < 1e-12 else s

    @property
    def length(self) -> float:
        return abs(self.sweep) * self.radius

    def point_at(self, s: float) -> Point:
        L = self.length
        a = self.a0 + (self.sweep * (s / L) if L else 0.0)
        r = self.radius
        return (self.c[0] + r * math.cos(a), self.c[1] + r * math.sin(a))

    def tangent_at(self, s: float) -> Point:
        L = self.length
        a = self.a0 + (self.sweep * (s / L) if L else 0.0)
        sg = -1.0 if self.cw else 1.0
        return (-math.sin(a) * sg, math.cos(a) * sg)

    def split(self, s: float) -> tuple["Arc", "Arc"]:
        m = self.point_at(s)
        return Arc(self.p0, m, self.c, self.cw), Arc(m, self.p1, self.c, self.cw)

    def reversed(self) -> "Arc":
        return Arc(self.p1, self.p0, self.c, not self.cw)

    def sample(self, max_step: float = 1.0) -> list[Point]:
        n = max(2, int(math.ceil(self.length / max_step)) + 1, int(abs(self.sweep) / 0.15) + 1)
        return [self.point_at(self.length * i / (n - 1)) for i in range(n)]

    def midpoint(self) -> Point:
        return self.point_at(self.length / 2)

    def transformed(self, fn) -> "Arc":
        # fn musí být shodnost (rotace+posun) bez zrcadlení
        return Arc(fn(self.p0), fn(self.p1), fn(self.c), self.cw)


Segment = Line | Arc


@dataclass
class Path2D:
    segments: list[Segment]
    closed: bool = True

    @property
    def length(self) -> float:
        return sum(s.length for s in self.segments)

    @property
    def start(self) -> Point:
        return self.segments[0].p0

    @property
    def end(self) -> Point:
        return self.segments[-1].p1

    def start_tangent(self) -> Point:
        return self.segments[0].tangent_at(0.0)

    def end_tangent(self) -> Point:
        s = self.segments[-1]
        return s.tangent_at(s.length)

    def reversed(self) -> "Path2D":
        return Path2D([s.reversed() for s in reversed(self.segments)], self.closed)

    def sample(self, max_step: float = 1.0) -> list[Point]:
        pts: list[Point] = []
        for s in self.segments:
            sp = s.sample(max_step)
            pts.extend(sp if not pts else sp[1:])
        return pts

    def signed_area(self) -> float:
        p = np.array(self.sample(0.5))
        x, y = p[:, 0], p[:, 1]
        return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))

    def is_ccw(self) -> bool:
        return self.signed_area() > 0

    def split_at(self, lengths: Sequence[float]) -> list[Segment]:
        """Rozdělí dráhu v zadaných délkách od začátku (vzestupně)."""
        out: list[Segment] = []
        cuts = sorted(l for l in lengths if 0 < l < self.length)
        pos = 0.0
        ci = 0
        for seg in self.segments:
            seg_end = pos + seg.length
            cur, cur_start = seg, pos
            while ci < len(cuts) and cuts[ci] < seg_end - 1e-9:
                local = cuts[ci] - cur_start
                if local > 1e-9:
                    a, b = cur.split(local)
                    out.append(a)
                    cur, cur_start = b, cuts[ci]
                ci += 1
            out.append(cur)
            pos = seg_end
        return out

    def transformed(self, fn) -> "Path2D":
        return Path2D([s.transformed(fn) for s in self.segments], self.closed)


def circle_path(cx: float, cy: float, r: float, cw: bool = False, start_angle: float = 0.0) -> Path2D:
    """Celá kružnice jako dva půloblouky (jednoznačné pro G2/G3 i CadQuery)."""
    a = start_angle
    p0 = (cx + r * math.cos(a), cy + r * math.sin(a))
    p1 = (cx - r * math.cos(a), cy - r * math.sin(a))
    c = (cx, cy)
    return Path2D([Arc(p0, p1, c, cw), Arc(p1, p0, c, cw)], True)


# ---------------------------------------------------------------- prokládání

def _circle3(a, b, c):
    ax, ay = a
    bx, by = b
    cx, cy = c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return (ux, uy), math.hypot(ax - ux, ay - uy)


def _line_ok(pts: np.ndarray, i: int, j: int, tol: float) -> bool:
    a, b = pts[i], pts[j]
    d = b - a
    L = math.hypot(*d)
    if L < 1e-12:
        return False
    seg = pts[i + 1 : j]
    if len(seg) == 0:
        return True
    cross = np.abs(d[0] * (seg[:, 1] - a[1]) - d[1] * (seg[:, 0] - a[0])) / L
    proj = ((seg - a) @ d) / L
    return bool(np.all(cross <= tol) and np.all(proj > -tol) and np.all(proj < L + tol))


def _arc_fit(pts: np.ndarray, i: int, j: int, tol: float, max_r: float):
    m = (i + j) // 2
    res = _circle3(pts[i], pts[m], pts[j])
    if res is None:
        return None
    c, r = res
    if r > max_r:
        return None
    seg = pts[i : j + 1]
    dr = np.abs(np.hypot(seg[:, 0] - c[0], seg[:, 1] - c[1]) - r)
    if np.any(dr > tol):
        return None
    # monotónní směr a sagita tětiv
    v = seg - np.array(c)
    ang = np.arctan2(v[:, 1], v[:, 0])
    dang = np.diff(ang)
    dang = (dang + math.pi) % TWO_PI - math.pi
    if not (np.all(dang > 0) or np.all(dang < 0)):
        return None
    if abs(dang.sum()) > math.radians(340):
        return None
    if np.max(np.abs(dang)) > 2 * math.acos(max(-1.0, 1 - tol / r)) * 1.5:
        # body jsou příliš řídké (např. rohy mnohoúhelníku), nejde o oblouk
        return None
    cw = bool(dang[0] < 0)
    return Arc(_pt(pts[i]), _pt(pts[j]), _pt(c), cw)


def fit_segments(points: Iterable, closed: bool = True, tol: float = 0.005, max_r: float = 5000.0) -> Path2D:
    """Proloží posloupnost bodů úsečkami a oblouky v toleranci `tol` (mm).

    Hladké křivky (evolventy, zaoblení z offsetu) se tak převedou na G2/G3
    místo řetězu krátkých úseček.
    """
    p = np.asarray(list(points), dtype=float)
    if closed and len(p) > 1 and np.allclose(p[0], p[-1]):
        p = p[:-1]
    # odstranit duplicitní body
    keep = [0]
    for k in range(1, len(p)):
        if np.hypot(*(p[k] - p[keep[-1]])) > 1e-6:
            keep.append(k)
    p = p[keep]
    if closed:
        p = np.vstack([p, p[:1]])
    n = len(p)
    segs: list[Segment] = []
    i = 0
    while i < n - 1:
        best_line = i + 1
        j = i + 2
        while j < n and _line_ok(p, i, j, tol):
            best_line = j
            j += 1
        best_arc, arc = None, None
        j = i + 2
        while j < n:
            a = _arc_fit(p, i, j, tol, max_r)
            if a is None:
                break
            best_arc, arc = j, a
            j += 1
        if arc is not None and best_arc > best_line:
            segs.append(arc)
            i = best_arc
        else:
            segs.append(Line(_pt(p[i]), _pt(p[best_line])))
            i = best_line
    return Path2D(segs, closed)


def rotate_translate(angle_rad: float, dx: float, dy: float):
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)

    def fn(p: Point) -> Point:
        return (p[0] * ca - p[1] * sa + dx, p[0] * sa + p[1] * ca + dy)

    return fn
