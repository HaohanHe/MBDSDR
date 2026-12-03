#!/usr/bin/env python3
"""Generate the first batch of schematic equipment GLBs.

This script is intentionally separate from ``generate_demo_models.py``: the six
existing demo GLBs are not touched.  New assets live under
``app/src/main/assets/models/equipment`` so callers cannot accidentally shadow
the old ones.

Design rules (see design/3d-equipment-and-guidance.md, part 3):

* only Box / Cylinder / Sphere / thin ring primitives;
* authored in meters, real scene dimensions, no demo normalization;
* ground equipment has its origin at the base centre, ``+Y`` up, ``+Z`` the
  pointing axis; the satellite icon is centred on its body instead;
* every mesh is merged into one primitive per kinematic group with per-vertex
  colour, so a model costs at most one draw call per joint group and uses one
  shared material (well inside the <=3 material budget);
* joints are real glTF nodes named ``azimuth`` / ``elevation`` / ``ra`` /
  ``dec`` so runtime code can rotate them without skeletal animation.

The models remain educational schematics: they imply no RF, optical or orbital
performance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

Vec3 = tuple[float, float, float]
Tri = tuple[int, int, int]
TAU = 2.0 * math.pi
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "app/src/main/assets/models/equipment"
GENERATOR = "local procedural geometry; no third-party assets"
USAGE = "educational schematic; not engineering or scientific measurement geometry"
LICENSE = "locally generated; no third-party model/texture assets"
COORDINATES = "meters; +Y up; +Z pointing/forward; ground base centered at y=0"

# Palette from design part 3.2 (linear-ish sRGB values, alpha 1).
PALETTE = {
    "aluminum": (0.702, 0.749, 0.780, 1.0),
    "steel": (0.420, 0.478, 0.522, 1.0),
    "graphite": (0.075, 0.090, 0.106, 1.0),
    "copper": (0.620, 0.302, 0.110, 1.0),
    "ivory": (0.859, 0.878, 0.859, 1.0),
    "rubber": (0.035, 0.039, 0.043, 1.0),
    "screen": (0.024, 0.122, 0.188, 1.0),
    "amber": (0.961, 0.522, 0.078, 1.0),
    "blue": (0.051, 0.361, 0.620, 1.0),
    "black": (0.018, 0.023, 0.028, 1.0),
    "status-cyan": (0.349, 0.890, 1.000, 1.0),
}

# Per-model LOD0 triangle ceiling from design part 1.2.2.
TRIANGLE_BUDGET = {
    "rotator": 1200,
    "equatorial-mount": 1800,
    "spectrum-analyzer": 800,
    "sdr-chain": 600,
    "antenna-array": 1800,
    "satellite-icon": 300,
}


def add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a: Vec3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def length(a: Vec3) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Vec3) -> Vec3:
    n = length(a)
    if n < 1e-12:
        raise ValueError("zero-length direction")
    return mul(a, 1.0 / n)


def basis(axis: Vec3) -> tuple[Vec3, Vec3, Vec3]:
    d = unit(axis)
    ref = (0.0, 1.0, 0.0) if abs(d[1]) < 0.9 else (1.0, 0.0, 0.0)
    x = unit(cross(ref, d))
    y = unit(cross(d, x))
    return x, y, d


@dataclass
class Mesh:
    positions: list[Vec3] = field(default_factory=list)
    normals: list[Vec3] = field(default_factory=list)
    indices: list[Tri] = field(default_factory=list)

    @property
    def triangles(self) -> int:
        return len(self.indices)

    def vertex(self, p: Vec3, n: Vec3) -> int:
        self.positions.append(tuple(float(v) for v in p))
        self.normals.append(unit(n))
        return len(self.positions) - 1

    def face(self, points: Sequence[Vec3], normal: Vec3 | None = None) -> None:
        if len(points) not in (3, 4):
            raise ValueError("face needs three or four points")
        n = normal if normal is not None else unit(cross(sub(points[1], points[0]), sub(points[2], points[0])))
        start = len(self.positions)
        for p in points:
            self.vertex(p, n)
        if len(points) == 3:
            self.indices.append((start, start + 1, start + 2))
        else:
            self.indices.extend(((start, start + 1, start + 2), (start, start + 2, start + 3)))


def box_mesh(center: Vec3, size: Vec3, axes: tuple[Vec3, Vec3, Vec3] | None = None) -> Mesh:
    ax, ay, az = axes if axes is not None else ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    hx, hy, hz = size[0] / 2, size[1] / 2, size[2] / 2
    local = [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz),
             (-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]
    points = [add(center, add(mul(ax, p[0]), add(mul(ay, p[1]), mul(az, p[2])))) for p in local]
    mesh = Mesh()
    faces = [((0, 3, 2, 1), mul(az, -1)), ((4, 5, 6, 7), az),
             ((0, 4, 7, 3), mul(ax, -1)), ((1, 2, 6, 5), ax),
             ((0, 1, 5, 4), mul(ay, -1)), ((3, 7, 6, 2), ay)]
    for ids, normal in faces:
        mesh.face([points[i] for i in ids], normal)
    return mesh


def cylinder_mesh(a: Vec3, b: Vec3, radius: float, segments: int = 16,
                  caps: bool = True, radius_b: float | None = None) -> Mesh:
    axis = sub(b, a)
    if length(axis) < 1e-10:
        raise ValueError("cylinder endpoints coincide")
    x, y, d = basis(axis)
    rb = radius if radius_b is None else radius_b
    mesh = Mesh()
    lower: list[int] = []
    upper: list[int] = []
    for i in range(segments):
        t = i * TAU / segments
        radial = add(mul(x, math.cos(t)), mul(y, math.sin(t)))
        p0 = add(a, mul(radial, radius))
        p1 = add(b, mul(radial, rb))
        start = len(mesh.positions)
        mesh.vertex(p0, radial)
        mesh.vertex(p1, radial)
        lower.append(start)
        upper.append(start + 1)
    for i in range(segments):
        j = (i + 1) % segments
        mesh.indices.append((lower[i], lower[j], upper[j]))
        mesh.indices.append((lower[i], upper[j], upper[i]))
    if caps:
        c0, c1 = mesh.vertex(a, mul(d, -1)), mesh.vertex(b, d)
        for i in range(segments):
            j = (i + 1) % segments
            mesh.indices.append((c0, lower[j], lower[i]))
            mesh.indices.append((c1, upper[i], upper[j]))
    return mesh


def beam_mesh(a: Vec3, b: Vec3, width: float, depth: float | None = None) -> Mesh:
    d = unit(sub(b, a))
    x, y, _ = basis(d)
    center = mul(add(a, b), 0.5)
    return box_mesh(center, (width, depth if depth is not None else width, length(sub(b, a))), (x, y, d))


def sphere_mesh(center: Vec3, radius: Vec3, segments: int = 12, rings: int = 6) -> Mesh:
    mesh = Mesh()
    for j in range(rings + 1):
        v = math.pi * j / rings
        for i in range(segments):
            u = TAU * i / segments
            n = (math.sin(v) * math.cos(u), math.cos(v), math.sin(v) * math.sin(u))
            mesh.vertex(add(center, (n[0] * radius[0], n[1] * radius[1], n[2] * radius[2])), n)
    for j in range(rings):
        for i in range(segments):
            k = (i + 1) % segments
            a = j * segments + i
            b = j * segments + k
            c = (j + 1) * segments + k
            d = (j + 1) * segments + i
            if j == 0:
                mesh.indices.append((a, c, d))
            elif j == rings - 1:
                mesh.indices.append((a, b, c))
            else:
                mesh.indices.extend(((a, b, c), (a, c, d)))
    return mesh


def ring_mesh(center: Vec3, major: float, minor: float, axis: Vec3 = (0.0, 1.0, 0.0),
              segments: int = 24, sides: int = 5) -> Mesh:
    x, y, d = basis(axis)
    mesh = Mesh()
    for i in range(segments):
        u = TAU * i / segments
        radial = add(mul(x, math.cos(u)), mul(y, math.sin(u)))
        for j in range(sides):
            v = TAU * j / sides
            n = add(mul(radial, math.cos(v)), mul(d, math.sin(v)))
            p = add(center, add(mul(radial, major), mul(n, minor)))
            mesh.vertex(p, n)
    for i in range(segments):
        for j in range(sides):
            a = i * sides + j
            b = ((i + 1) % segments) * sides + j
            c = ((i + 1) % segments) * sides + (j + 1) % sides
            e = i * sides + (j + 1) % sides
            mesh.indices.extend(((a, b, c), (a, c, e)))
    return mesh


@dataclass
class Part:
    name: str
    mesh: Mesh
    color: str

    @property
    def rgba(self) -> tuple[float, float, float, float]:
        return PALETTE[self.color]


@dataclass
class Group:
    name: str
    pivot: Vec3
    parent: str | None
    parts: list[Part] = field(default_factory=list)

    def add(self, name: str, mesh: Mesh, color: str) -> None:
        self.parts.append(Part(name, mesh, color))

    def box(self, name: str, center: Vec3, size: Vec3, color: str, axes=None) -> None:
        self.add(name, box_mesh(center, size, axes), color)

    def cylinder(self, name: str, a: Vec3, b: Vec3, radius: float, color: str,
                 segments: int = 16, caps: bool = True, radius_b: float | None = None) -> None:
        self.add(name, cylinder_mesh(a, b, radius, segments, caps, radius_b), color)

    def beam(self, name: str, a: Vec3, b: Vec3, width: float, color: str, depth: float | None = None) -> None:
        self.add(name, beam_mesh(a, b, width, depth), color)

    def ring(self, name: str, center: Vec3, major: float, minor: float, color: str,
             axis: Vec3 = (0.0, 1.0, 0.0), segments: int = 24, sides: int = 5) -> None:
        self.add(name, ring_mesh(center, major, minor, axis, segments, sides), color)

    def sphere(self, name: str, center: Vec3, radius: float, color: str,
               segments: int = 12, rings: int = 6) -> None:
        self.add(name, sphere_mesh(center, (radius, radius, radius), segments, rings), color)


class EquipmentModel:
    def __init__(self, name: str, description: str, centered: bool = False):
        self.name = name
        self.description = description
        self.centered = centered
        self.groups: list[Group] = []
        self.source: dict = {}
        self._group_by_name: dict[str, Group] = {}

    def group(self, name: str, pivot: Vec3 = (0.0, 0.0, 0.0), parent: str | None = None) -> Group:
        if name in self._group_by_name:
            raise ValueError(f"{self.name}: duplicate group {name}")
        if parent is not None and parent not in self._group_by_name:
            raise ValueError(f"{self.name}: parent group {parent} must be declared first")
        g = Group(name, pivot, parent)
        self.groups.append(g)
        self._group_by_name[name] = g
        return g

    @property
    def triangles(self) -> int:
        return sum(part.mesh.triangles for g in self.groups for part in g.parts)

    def components(self) -> list[str]:
        return [part.name for g in self.groups for part in g.parts]

    def validate(self) -> dict:
        if not self.groups:
            raise ValueError(f"{self.name}: no groups")
        names = self.components()
        if len(names) != len(set(names)):
            raise ValueError(f"{self.name}: component names must be unique")
        budget = TRIANGLE_BUDGET[self.name]
        if self.triangles > budget:
            raise ValueError(f"{self.name}: {self.triangles} triangles exceeds {budget}")
        all_positions = [p for g in self.groups for part in g.parts for p in part.mesh.positions]
        if not all_positions:
            raise ValueError(f"{self.name}: no vertices")
        min_y = min(p[1] for p in all_positions)
        max_y = max(p[1] for p in all_positions)
        if self.centered:
            if not (min_y < 0.0 < max_y) or max(abs(min_y), abs(max_y)) > 0.3:
                raise ValueError(f"{self.name}: centered model origin is not inside the body")
        elif abs(min_y) > 1e-6:
            raise ValueError(f"{self.name}: base is not grounded at y=0 ({min_y})")
        for g in self.groups:
            for part in g.parts:
                m = part.mesh
                if len(m.positions) != len(m.normals) or not m.indices:
                    raise ValueError(f"{self.name}/{part.name}: invalid mesh arrays")
                if any(not math.isfinite(v) for p in m.positions for v in p):
                    raise ValueError(f"{self.name}/{part.name}: non-finite position")
                if any(not math.isfinite(v) for n in m.normals for v in n):
                    raise ValueError(f"{self.name}/{part.name}: non-finite normal")
                if any(i < 0 or i >= len(m.positions) for tri in m.indices for i in tri):
                    raise ValueError(f"{self.name}/{part.name}: index out of range")
        return {"triangles": self.triangles, "groups": len(self.groups),
                "components": len(names), "min_y": min_y, "max_height_m": max_y}


# ---------------------------------------------------------------------------
# Builders (coordinates and part sizes follow design part 3.3--3.7)
# ---------------------------------------------------------------------------


def build_rotator() -> EquipmentModel:
    m = EquipmentModel("rotator", "Azimuth-elevation antenna rotator head; schematic, no load or pointing accuracy.")
    m.source.update({"device": "azimuth-elevation antenna rotator", "head_height_m": 0.50,
                     "max_width_m": 0.30, "mast_not_included": True, "schematic": True})
    base = m.group("base", (0.0, 0.0, 0.0))
    base.box("base-plate", (0.0, 0.02, 0.0), (0.26, 0.04, 0.26), "graphite")
    base.cylinder("azimuth-bearing", (0.0, 0.22, 0.0), (0.0, 0.25, 0.0), 0.075, "steel", 20)
    base.ring("azimuth-ring", (0.0, 0.215, 0.0), 0.109, 0.006, "status-cyan", (0.0, 1.0, 0.0), 24, 5)
    base.box("control-box", (0.18, 0.06, 0.0), (0.12, 0.08, 0.06), "graphite")
    base.sphere("status-led", (0.24, 0.10, 0.02), 0.008, "status-cyan", 10, 5)
    base.cylinder("cable-a", (0.18, 0.06, 0.03), (0.12, 0.05, 0.06), 0.004, "black", 8, False)
    base.cylinder("cable-b", (0.12, 0.05, 0.06), (0.06, 0.09, 0.05), 0.004, "black", 8, False)
    base.cylinder("cable-c", (0.06, 0.09, 0.05), (0.03, 0.14, 0.02), 0.004, "black", 8, False)

    az = m.group("azimuth", (0.0, 0.22, 0.0), "base")
    az.cylinder("azimuth-housing", (0.0, 0.04, 0.0), (0.0, 0.22, 0.0), 0.10, "aluminum", 20)
    az.box("fork-left", (-0.115, 0.34, 0.0), (0.035, 0.24, 0.08), "aluminum")
    az.box("fork-right", (0.115, 0.34, 0.0), (0.035, 0.24, 0.08), "aluminum")
    az.box("fork-crossbar", (0.0, 0.46, 0.0), (0.27, 0.05, 0.08), "aluminum")

    el = m.group("elevation", (0.0, 0.38, 0.0), "azimuth")
    el.cylinder("elevation-axle", (-0.16, 0.38, 0.0), (0.16, 0.38, 0.0), 0.022, "steel", 16)
    el.box("payload-clamp", (0.0, 0.41, 0.0), (0.12, 0.05, 0.12), "graphite")
    # 负载转接轴沿局部 +Z：方位/俯仰四元数直接把它指向目标，而不是竖着当桅杆。
    el.cylinder("payload-adapter", (0.0, 0.47, 0.0), (0.0, 0.47, 0.06), 0.03, "aluminum", 16)
    return m


def build_equatorial() -> EquipmentModel:
    m = EquipmentModel("equatorial-mount", "German equatorial mount, polar axis at a 40 degree latitude for illustration.")
    m.source.update({"device": "German equatorial mount (EQ5 class)", "latitude_deg": 40.0,
                     "head_m": 0.30, "tripod_m": 1.12, "counterweight_kg": "4--5 x1--2 (nominal)",
                     "schematic": True})
    lat = math.radians(40.0)
    polar = (0.0, math.sin(lat), -math.cos(lat))
    ra_pivot = (0.0, 1.20, 0.0)
    dec_pivot = add(ra_pivot, mul(polar, 0.28))

    static = m.group("static", (0.0, 0.0, 0.0))
    for i, angle in enumerate((math.pi / 2, math.pi / 2 + TAU / 3, math.pi / 2 + 2 * TAU / 3)):
        foot = (0.55 * math.cos(angle), 0.02, 0.55 * math.sin(angle))
        top = (0.075 * math.cos(angle), 1.02, 0.075 * math.sin(angle))
        static.beam(f"tripod-leg-{i + 1}", top, foot, 0.032, "aluminum")
        static.box(f"tripod-foot-{i + 1}", (foot[0], 0.012, foot[2]), (0.07, 0.024, 0.07), "rubber")
    static.cylinder("tripod-hub", (0.0, 1.00, 0.0), (0.0, 1.12, 0.0), 0.08, "graphite", 20)
    static.box("eq-base", (0.0, 1.15, 0.0), (0.18, 0.10, 0.18), "aluminum")
    static.box("control-box", (0.12, 1.13, 0.0), (0.10, 0.06, 0.05), "graphite")
    static.sphere("status-led", (0.18, 1.16, 0.0), 0.006, "status-cyan", 10, 5)

    ra = m.group("ra", ra_pivot, "static")
    ra.cylinder("ra-housing", ra_pivot, dec_pivot, 0.055, "aluminum", 20)
    ra.cylinder("ra-circle", add(dec_pivot, mul(polar, -0.004)), add(dec_pivot, mul(polar, 0.006)), 0.075,
                "ivory", 20)
    ra.cylinder("polar-scope", add(ra_pivot, mul(polar, -0.06)), add(ra_pivot, mul(polar, 0.02)), 0.018,
                "black", 12)
    ra.cylinder("cw-shaft", add(ra_pivot, mul(polar, -0.02)), add(ra_pivot, mul(polar, -0.47)), 0.018,
                "steel", 12)
    for i, dist in enumerate((0.25, 0.38)):
        center = add(ra_pivot, mul(polar, -dist))
        ra.cylinder(f"cw-{i + 1}", add(center, mul(polar, -0.03)), add(center, mul(polar, 0.03)), 0.09,
                    "graphite", 20)
    ra.ring("status-ring", add(ra_pivot, mul(polar, 0.06)), 0.062, 0.005, "status-cyan", polar, 20, 5)

    dec = m.group("dec", dec_pivot, "ra")
    dec.cylinder("dec-housing", (-0.11, dec_pivot[1], dec_pivot[2]), (0.11, dec_pivot[1], dec_pivot[2]),
                 0.045, "steel", 16)
    # 鳩尾板的指向轴就是 DEC 组局部 +Z；运行时 dec 四元数把它从南地平抬到目标赤纬。
    saddle_center = (dec_pivot[0], dec_pivot[1], dec_pivot[2] + 0.055)
    dec.box("saddle", saddle_center, (0.16, 0.05, 0.05), "graphite")
    dovetail_center = (dec_pivot[0], dec_pivot[1], dec_pivot[2] + 0.10)
    dec.box("dovetail", dovetail_center, (0.20, 0.05, 0.03), "aluminum")
    return m


def build_spectrum() -> EquipmentModel:
    m = EquipmentModel("spectrum-analyzer", "3--4U desktop spectrum analyzer; screen is schematic, not a measured trace.")
    m.source.update({"device": "bench spectrum analyzer", "body_m": [0.48, 0.18, 0.50],
                     "desktop_y_m": 0.75, "screen_tilt_deg": 10.0, "screen_is_panel": True, "schematic": True})
    g = m.group("body", (0.0, 0.0, 0.0))
    g.box("body", (0.0, 0.09, 0.0), (0.48, 0.18, 0.50), "graphite")
    g.box("front-panel", (0.0, 0.09, 0.255), (0.46, 0.16, 0.015), "aluminum")
    g.box("screen", (-0.06, 0.10, 0.266), (0.26, 0.12, 0.006), "screen")
    for i, x in enumerate((0.14, 0.18, 0.22)):
        g.cylinder(f"knob-{i + 1}", (x, 0.08, 0.263), (x, 0.08, 0.283), 0.014, "rubber", 14)
    for i, (x, color) in enumerate(((-0.19, "copper"), (-0.16, "steel"))):
        g.cylinder(f"connector-{i + 1}", (x, 0.04, 0.263), (x, 0.04, 0.283), 0.008, color, 12)
    g.box("handle", (0.0, 0.195, 0.0), (0.20, 0.02, 0.03), "graphite")
    for i, (x, z) in enumerate(((-0.21, -0.21), (0.21, -0.21), (-0.21, 0.21), (0.21, 0.21))):
        g.box(f"foot-{i + 1}", (x, 0.01, z), (0.04, 0.02, 0.04), "rubber")
    for i in range(5):
        z = -0.16 + i * 0.08
        g.box(f"vent-{i + 1}", (0.241, 0.09, z), (0.004, 0.06, 0.008), "black")
    g.sphere("status-led", (0.22, 0.16, 0.266), 0.006, "status-cyan", 10, 5)
    return m


def build_sdr_chain() -> EquipmentModel:
    m = EquipmentModel("sdr-chain", "Generic SDR receiver box with SMA, USB and a multi-segment coax run; 2x enlarged in scene.")
    m.source.update({"device": "generic SDR receiver + cables", "host_m": [0.12, 0.035, 0.08],
                     "scene_scale": 2.0, "coax_segments": 5, "usb_segments": 3, "schematic": True})
    g = m.group("sdr", (0.0, 0.0, 0.0))
    g.box("host", (0.0, 0.0175, 0.0), (0.12, 0.035, 0.08), "aluminum")
    g.cylinder("sma", (0.05, 0.0175, 0.04), (0.05, 0.0175, 0.06), 0.006, "steel", 12)
    g.box("usb-c", (-0.05, 0.0175, 0.04), (0.012, 0.006, 0.004), "black")
    usb_points = [(-0.05, 0.0175, 0.042), (-0.09, 0.028, 0.05), (-0.13, 0.018, 0.075), (-0.17, 0.008, 0.10)]
    for i, (a, b) in enumerate(zip(usb_points, usb_points[1:])):
        g.cylinder(f"usb-cable-{i + 1}", a, b, 0.003, "black", 8, False)
    coax_points = [(0.05, 0.0175, 0.06), (0.05, 0.045, 0.10), (0.02, 0.075, 0.14),
                   (-0.02, 0.055, 0.18), (-0.05, 0.025, 0.21), (0.06, 0.012, 0.245)]
    for i, (a, b) in enumerate(zip(coax_points, coax_points[1:])):
        g.cylinder(f"coax-{i + 1}", a, b, 0.004, "black", 8, False)
    ferrite_dir = unit(sub(coax_points[2], coax_points[1]))
    ferrite_center = coax_points[1]
    g.cylinder("ferrite", add(ferrite_center, mul(ferrite_dir, -0.0125)),
               add(ferrite_center, mul(ferrite_dir, 0.0125)), 0.012, "graphite", 12)
    g.cylinder("mast-connector", (0.06, 0.0, 0.245), (0.06, 0.02, 0.245), 0.005, "steel", 12)
    g.sphere("status-led", (0.05, 0.03, 0.03), 0.003, "status-cyan", 8, 4)
    return m


def build_antenna_array() -> EquipmentModel:
    m = EquipmentModel("antenna-array", "Tripod-mounted three-element array; indoor mast compressed to 2.4 m.")
    m.source.update({"device": "three-element Yagi array on tripod", "tripod_m": 1.10,
                     "mast_indoor_m": 1.20, "mast_real_range_m": [3.0, 6.0],
                     "elements": 3, "indoor_compressed": True, "schematic": True})
    static = m.group("static", (0.0, 0.0, 0.0))
    for i, angle in enumerate((math.pi / 2, math.pi / 2 + TAU / 3, math.pi / 2 + 2 * TAU / 3)):
        foot = (0.65 * math.cos(angle), 0.02, 0.65 * math.sin(angle))
        top = (0.075 * math.cos(angle), 1.08, 0.075 * math.sin(angle))
        static.beam(f"tripod-leg-{i + 1}", top, foot, 0.032, "aluminum")
        static.box(f"tripod-foot-{i + 1}", (foot[0], 0.012, foot[2]), (0.07, 0.024, 0.07), "rubber")
        static.beam(f"guy-{i + 1}", (0.0, 2.32, 0.0),
                    (1.5 * math.cos(angle + 0.3), 0.02, 1.5 * math.sin(angle + 0.3)), 0.004, "steel")
    static.cylinder("tripod-hub", (0.0, 1.05, 0.0), (0.0, 1.15, 0.0), 0.07, "graphite", 20)
    static.cylinder("mast", (0.0, 1.15, 0.0), (0.0, 2.35, 0.0), 0.03, "aluminum", 16)
    static.box("splitter", (0.0, 2.25, 0.10), (0.10, 0.06, 0.08), "graphite")

    az = m.group("azimuth", (0.0, 2.35, 0.0), "static")
    az.cylinder("rotator", (0.0, 2.30, 0.0), (0.0, 2.40, 0.0), 0.05, "graphite", 16)
    az.ring("rotator-ring", (0.0, 2.405, 0.0), 0.06, 0.004, "status-cyan", (0.0, 1.0, 0.0), 20, 5)
    az.beam("crossboom", (-0.5, 2.40, 0.0), (0.5, 2.40, 0.0), 0.04, "aluminum")
    for unit_index, x in enumerate((-0.35, 0.0, 0.35)):
        label = f"yagi-{unit_index + 1}"
        az.box(f"{label}-boom", (x, 2.40, 0.0), (0.03, 0.03, 0.70), "aluminum")
        for i, (z, span, color) in enumerate(((0.30, 0.50, "aluminum"),
                                              (0.05, 0.46, "copper"),
                                              (-0.25, 0.40, "aluminum"))):
            az.cylinder(f"{label}-element-{i + 1}", (x - span / 2, 2.42, z), (x + span / 2, 2.42, z),
                        0.006, color, 10)
        az.sphere(f"{label}-status-led", (x, 2.38, -0.35), 0.005, "status-cyan", 8, 4)
        az.cylinder(f"harness-{unit_index + 1}", (x, 2.38, 0.0), (0.0, 2.25, 0.10), 0.004, "black", 8, False)
    return m


def build_satellite() -> EquipmentModel:
    m = EquipmentModel("satellite-icon", "Icon-level satellite: body, two solar wings, dish, antenna and beacon.",
                       centered=True)
    m.source.update({"device": "satellite icon", "body_m": [0.25, 0.25, 0.35],
                     "wings_m": [0.50, 0.02, 0.20], "shell_radius_m": 54.0,
                     "angular_size_deg": [0.5, 0.8], "schematic": True})
    g = m.group("satellite", (0.0, 0.0, 0.0))
    g.box("body", (0.0, 0.0, 0.0), (0.25, 0.25, 0.35), "amber")
    g.box("wing-left", (-0.38, 0.0, 0.0), (0.50, 0.02, 0.20), "blue")
    g.box("wing-right", (0.38, 0.0, 0.0), (0.50, 0.02, 0.20), "blue")
    g.cylinder("wing-strut-1", (-0.13, 0.0, 0.0), (-0.125, 0.0, 0.0), 0.010, "steel", 8)
    g.cylinder("wing-strut-2", (0.125, 0.0, 0.0), (0.13, 0.0, 0.0), 0.010, "steel", 8)
    g.cylinder("dish", (0.0, 0.12, 0.15), (0.0, 0.12, 0.19), 0.08, "aluminum", 16)
    g.cylinder("antenna", (0.10, -0.245, 0.0), (0.10, 0.005, 0.0), 0.003, "steel", 8)
    g.sphere("beacon", (0.0, 0.15, 0.0), 0.010, "status-cyan", 8, 4)
    return m


BUILDERS = [build_rotator, build_equatorial, build_spectrum, build_sdr_chain,
            build_antenna_array, build_satellite]


# ---------------------------------------------------------------------------
# GLB writer: one primitive per group, COLOR_0 vertex colours, one material
# ---------------------------------------------------------------------------


def pad(data: bytes, alignment: int = 4) -> bytes:
    return data + b"\x00" * ((-len(data)) % alignment)


def floats(values: Iterable[float]) -> bytes:
    values = list(values)
    return struct.pack("<" + "f" * len(values), *values)


def group_geometry(model: EquipmentModel, group: Group) -> tuple[bytes, bytes, bytes, bytes, int]:
    """Return positions, normals, colors, indices and triangle count for a group."""
    positions: list[float] = []
    normals: list[float] = []
    colors: list[float] = []
    indices: list[int] = []
    for part in group.parts:
        base = len(positions) // 3
        for p, n in zip(part.mesh.positions, part.mesh.normals):
            positions.extend(sub(p, group.pivot))
            normals.extend(n)
            colors.extend(part.rgba)
        for tri in part.mesh.indices:
            indices.extend((base + tri[0], base + tri[1], base + tri[2]))
    pos_data = floats(positions)
    nrm_data = floats(normals)
    col_data = floats(colors)
    component_type = 5123 if len(positions) // 3 <= 65535 else 5125
    code = "H" if component_type == 5123 else "I"
    idx_data = struct.pack("<" + code * len(indices), *indices)
    return pos_data, nrm_data, col_data, idx_data, len(indices) // 3


def glb_bytes(model: EquipmentModel) -> bytes:
    binary = bytearray()
    accessors: list[dict] = []
    buffer_views: list[dict] = []
    meshes: list[dict] = []
    nodes: list[dict] = []
    node_index: dict[str, int] = {}
    group_mesh_index: dict[str, int] = {}

    def push_accessor(data: bytes, target: int, component_type: int, count: int, type_name: str,
                      minmax: dict | None = None) -> int:
        while len(binary) % 4:
            binary.append(0)
        offset = len(binary)
        binary.extend(data)
        view_index = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        accessor = {"bufferView": view_index, "componentType": component_type, "count": count, "type": type_name}
        if minmax is not None:
            accessor.update(minmax)
        accessors.append(accessor)
        return len(accessors) - 1

    # Reserve root node index 0, then one node per group (parents declared first).
    nodes.append({"name": model.name, "children": []})
    for group in model.groups:
        pos_data, nrm_data, col_data, idx_data, _ = group_geometry(model, group)
        pos_values = struct.unpack("<" + "f" * (len(pos_data) // 4), pos_data)
        pos_count = len(pos_values) // 3
        mins = [min(pos_values[k::3]) for k in range(3)]
        maxs = [max(pos_values[k::3]) for k in range(3)]
        # group_geometry already emitted 16-bit indices for every batch.
        pos_acc = push_accessor(pos_data, 34962, 5126, pos_count, "VEC3", {"min": mins, "max": maxs})
        nrm_acc = push_accessor(nrm_data, 34962, 5126, pos_count, "VEC3")
        col_acc = push_accessor(col_data, 34962, 5126, pos_count, "VEC4")
        idx_acc = push_accessor(idx_data, 34963, 5123, len(idx_data) // 2, "SCALAR")
        meshes.append({"name": group.name, "primitives": [{
            "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc, "COLOR_0": col_acc},
            "indices": idx_acc, "material": 0, "mode": 4,
        }]})
        group_mesh_index[group.name] = len(meshes) - 1

        parent_pivot = (0.0, 0.0, 0.0) if group.parent is None else next(
            g.pivot for g in model.groups if g.name == group.parent)
        translation = sub(group.pivot, parent_pivot)
        node = {"name": group.name, "mesh": group_mesh_index[group.name],
                "translation": [float(v) for v in translation]}
        nodes.append(node)
        node_index[group.name] = len(nodes) - 1

    for group in model.groups:
        child = node_index[group.name]
        if group.parent is None:
            nodes[0].setdefault("children", []).append(child)
        else:
            nodes[node_index[group.parent]].setdefault("children", []).append(child)

    material = {
        "name": "surface",
        "pbrMetallicRoughness": {
            "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
            "metallicFactor": 0.35,
            "roughnessFactor": 0.55,
        },
        "doubleSided": True,
    }
    document = {
        "asset": {"version": "2.0", "generator": "MBDSDR equipment GLB writer", "copyright": LICENSE},
        "scene": 0,
        "scenes": [{"name": model.name, "nodes": [0]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": [material],
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(binary)}],
        "extras": {
            "name": model.name,
            "description": model.description,
            "usage": USAGE,
            "coordinate_system": COORDINATES,
            "generator": GENERATOR,
            "scientific_boundary": "Educational schematic only; no RF, optical or orbital performance is represented.",
            "groups": [{"name": g.name, "parent": g.parent, "pivot": list(g.pivot),
                        "components": [p.name for p in g.parts]} for g in model.groups],
            "vertex_colors": True,
            **model.source,
        },
    }
    binary.extend(b"\x00" * ((-len(binary)) % 4))
    json_data = pad(json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    bin_data = pad(bytes(binary))
    total = 12 + 8 + len(json_data) + 8 + len(bin_data)
    return (struct.pack("<4sII", b"glTF", 2, total)
            + struct.pack("<II", len(json_data), 0x4E4F534A) + json_data
            + struct.pack("<II", len(bin_data), 0x004E4942) + bin_data)


def parse_glb(data: bytes) -> tuple[dict, bytes]:
    if len(data) < 20:
        raise ValueError("truncated GLB")
    magic, version, total = struct.unpack_from("<4sII", data)
    if magic != b"glTF" or version != 2 or total != len(data):
        raise ValueError("invalid GLB header")
    json_length, json_type = struct.unpack_from("<II", data, 12)
    if json_type != 0x4E4F534A:
        raise ValueError("missing JSON chunk")
    document = json.loads(data[20:20 + json_length].decode("utf-8").rstrip("\x00 \t\r\n"))
    offset = 20 + json_length
    bin_length, bin_type = struct.unpack_from("<II", data, offset)
    if bin_type != 0x004E4942 or offset + 8 + bin_length != len(data):
        raise ValueError("invalid BIN chunk")
    return document, data[offset + 8:offset + 8 + bin_length]


def verify_glb(data: bytes, model: EquipmentModel) -> dict:
    doc, binary = parse_glb(data)
    if doc["asset"]["version"] != "2.0" or len(doc["buffers"]) != 1:
        raise ValueError(f"{model.name}: not a self-contained GLB 2.0")
    if doc["buffers"][0]["byteLength"] > len(binary):
        raise ValueError(f"{model.name}: buffer overrun")
    if any("uri" in entry for entry in doc.get("buffers", []) + doc.get("images", [])):
        raise ValueError(f"{model.name}: external URI found")
    if doc.get("images"):
        raise ValueError(f"{model.name}: unexpected texture/image")
    if len(doc.get("materials", [])) > 3:
        raise ValueError(f"{model.name}: material budget exceeded")
    triangles = 0
    primitives = 0
    all_positions: list[Vec3] = []
    # Accumulate node translations so grounding is judged in model space.
    nodes = doc["nodes"]
    world_translation: dict[int, Vec3] = {}
    stack = [(0, (0.0, 0.0, 0.0))]
    while stack:
        index, parent = stack.pop()
        node = nodes[index]
        local = tuple(float(v) for v in node.get("translation", (0.0, 0.0, 0.0)))
        world = add(parent, local)  # type: ignore[arg-type]
        world_translation[index] = world
        stack.extend((child, world) for child in node.get("children", []))
    mesh_translation = {node["mesh"]: world_translation[i]
                        for i, node in enumerate(nodes) if "mesh" in node}
    component_sizes = {5123: 2, 5125: 4, 5126: 4}
    component_counts = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}
    for mesh_index, mesh in enumerate(doc["meshes"]):
        offset = mesh_translation.get(mesh_index, (0.0, 0.0, 0.0))
        for primitive in mesh["primitives"]:
            primitives += 1
            if "COLOR_0" not in primitive["attributes"]:
                raise ValueError(f"{model.name}: missing COLOR_0 vertex colours")
            for accessor_index in primitive["attributes"].values():
                accessor = doc["accessors"][accessor_index]
                view = doc["bufferViews"][accessor["bufferView"]]
                size = component_sizes[accessor["componentType"]] * component_counts[accessor["type"]]
                if accessor["count"] * size > view["byteLength"]:
                    raise ValueError(f"{model.name}: accessor exceeds bufferView")
            index_acc = doc["accessors"][primitive["indices"]]
            pos_acc = doc["accessors"][primitive["attributes"]["POSITION"]]
            if index_acc["count"] % 3:
                raise ValueError(f"{model.name}: non-triangle index count")
            triangles += index_acc["count"] // 3
            view = doc["bufferViews"][pos_acc["bufferView"]]
            start = view.get("byteOffset", 0) + pos_acc.get("byteOffset", 0)
            values = struct.unpack_from("<" + "f" * (pos_acc["count"] * 3), binary, start)
            all_positions.extend(add(p, offset) for p in zip(values[0::3], values[1::3], values[2::3]))
    if triangles > TRIANGLE_BUDGET[model.name]:
        raise ValueError(f"{model.name}: triangle budget exceeded ({triangles})")
    if primitives != len(model.groups):
        raise ValueError(f"{model.name}: expected one primitive per group")
    min_y, max_y = min(p[1] for p in all_positions), max(p[1] for p in all_positions)
    if model.centered:
        if not (min_y < 0.0 < max_y) or max(abs(min_y), abs(max_y)) > 0.3:
            raise ValueError(f"{model.name}: centered model origin is not inside the body")
    elif abs(min_y) > 1e-5:
        raise ValueError(f"{model.name}: base is not grounded at y=0")
    names = {node.get("name") for node in doc["nodes"]}
    for group in model.groups:
        if group.name not in names:
            raise ValueError(f"{model.name}: missing node {group.name}")
    if doc["extras"]["name"] != model.name:
        raise ValueError(f"{model.name}: extras name mismatch")
    return {"triangles": triangles, "groups": len(model.groups), "primitives": primitives,
            "materials": len(doc["materials"]), "min_y": min_y, "max_y": max_y, "self_contained": True}


def provenance(model: EquipmentModel, data: bytes) -> dict:
    stats = verify_glb(data, model)
    return {
        "name": model.name,
        "file": f"{model.name}.glb",
        "generator": GENERATOR,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "triangles": stats["triangles"],
        "groups": [g.name for g in model.groups],
        "primitives": stats["primitives"],
        "materials": stats["materials"],
        "license_status": LICENSE,
        "usage": USAGE,
        "coordinate_system": COORDINATES,
        "components": model.components(),
        "description": model.description,
        "source_parameters": model.source,
        "validation": {
            "glb_version": "2.0",
            "external_uris": False,
            "textures": False,
            "vertex_colors": True,
            "base_min_y": stats["min_y"],
            "max_height_m": stats["max_y"],
            "triangle_budget": TRIANGLE_BUDGET[model.name],
            "under_1_mib": len(data) < 1024 * 1024,
        },
    }


def generate(output: Path) -> list[dict]:
    output.mkdir(parents=True, exist_ok=True)
    records = []
    for builder in BUILDERS:
        model = builder()
        model_stats = model.validate()
        data = glb_bytes(model)
        if len(data) >= 1024 * 1024:
            raise ValueError(f"{model.name}: exceeds 1 MiB")
        record = provenance(model, data)
        (output / f"{model.name}.glb").write_bytes(data)
        (output / f"{model.name}.provenance.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n")
        records.append({"name": model.name, "path": str(output / f"{model.name}.glb"),
                        "bytes": len(data), "sha256": record["sha256"],
                        "triangles": model_stats["triangles"], "groups": model_stats["groups"]})
    return records


def check(output: Path) -> list[dict]:
    records = []
    for builder in BUILDERS:
        model = builder()
        glb_path = output / f"{model.name}.glb"
        prov_path = output / f"{model.name}.provenance.json"
        if not glb_path.is_file() or not prov_path.is_file():
            raise ValueError(f"{model.name}: missing generated asset")
        record = provenance(model, glb_path.read_bytes())
        saved = json.loads(prov_path.read_text(encoding="utf-8"))
        for key in ("name", "file", "generator", "sha256", "bytes", "triangles", "groups",
                    "primitives", "materials", "license_status", "usage", "coordinate_system",
                    "components", "description", "source_parameters"):
            if saved.get(key) != record[key]:
                raise ValueError(f"{model.name}: provenance mismatch in {key}")
        records.append({"name": model.name, "bytes": record["bytes"], "sha256": record["sha256"],
                        "triangles": record["triangles"], "status": "valid"})
    return records


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--verify-repeat", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.verify_repeat and args.check:
            raise ValueError("--verify-repeat and --check are mutually exclusive")
        if args.check:
            records = check(args.output)
        else:
            first = generate(args.output)
            if args.verify_repeat:
                before = {r["name"]: (r["sha256"], hashlib.sha256(
                    (args.output / f"{r['name']}.provenance.json").read_bytes()).hexdigest()) for r in first}
                second = generate(args.output)
                after = {r["name"]: (r["sha256"], hashlib.sha256(
                    (args.output / f"{r['name']}.provenance.json").read_bytes()).hexdigest()) for r in second}
                if before != after:
                    raise ValueError("determinism check failed")
                records = [{**r, "hash_stable": True} for r in second]
            else:
                records = first
        for record in records:
            print(json.dumps(record, sort_keys=True))
        print(json.dumps({"status": "PASS", "models": len(records),
                          "mode": "check" if args.check else "generate"}, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
