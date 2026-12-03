#!/usr/bin/env python3
"""Generate six deterministic, self-contained educational schematic GLBs.

Python standard library only. Geometry is authored procedurally in meter-like
source units, uniformly normalized to a 2--3 m demo height, and centered on its
base. These models explain component layout; they are not engineering or
scientific measurement geometry and imply no RF/optical performance.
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
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "app/src/main/assets/models"
GENERATOR = "local procedural geometry; no third-party assets"
USAGE = "educational schematic; not engineering or scientific measurement geometry"
COORDINATES = "meters; +Y up; base at y=0"
LICENSE = "locally generated; no third-party model/texture assets"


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


def mix(a: Vec3, b: Vec3, t: float) -> Vec3:
    return add(a, mul(sub(b, a), t))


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
        if len(points) == 3:
            n = normal if normal is not None else unit(cross(sub(points[1], points[0]), sub(points[2], points[0])))
            start = len(self.positions)
            for p in points:
                self.vertex(p, n)
            self.indices.append((start, start + 1, start + 2))
        elif len(points) == 4:
            n = normal if normal is not None else unit(cross(sub(points[1], points[0]), sub(points[2], points[0])))
            start = len(self.positions)
            for p in points:
                self.vertex(p, n)
            self.indices.extend(((start, start + 1, start + 2), (start, start + 2, start + 3)))
        else:
            raise ValueError("face needs three or four points")

    def reversed(self) -> "Mesh":
        return Mesh(self.positions[:], self.normals[:], [(c, b, a) for a, b, c in self.indices])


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
        # A conical side gets a geometric face normal; cylinders get radial normals.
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


def tube_mesh(a: Vec3, b: Vec3, outer: float, inner: float, segments: int = 24) -> Mesh:
    outside = cylinder_mesh(a, b, outer, segments, caps=False)
    inside = cylinder_mesh(a, b, inner, segments, caps=False).reversed()
    mesh = Mesh(outside.positions + inside.positions, outside.normals + inside.normals,
               outside.indices + [(a + len(outside.positions), b + len(outside.positions), c + len(outside.positions))
                                  for a, b, c in inside.indices])
    x, y, d = basis(sub(b, a))
    for sign, p, n in ((1, b, d), (-1, a, mul(d, -1))):
        start = len(mesh.positions)
        for i in range(segments):
            t = i * TAU / segments
            radial = add(mul(x, math.cos(t)), mul(y, math.sin(t)))
            mesh.vertex(add(p, mul(radial, outer)), n)
            mesh.vertex(add(p, mul(radial, inner)), n)
        for i in range(segments):
            j = (i + 1) % segments
            q = (start + 2 * i, start + 2 * j, start + 2 * j + 1, start + 2 * i + 1)
            ids = q if sign == 1 else tuple(reversed(q))
            mesh.indices.extend(((ids[0], ids[1], ids[2]), (ids[0], ids[2], ids[3])))
    return mesh


def beam_mesh(a: Vec3, b: Vec3, width: float, depth: float | None = None) -> Mesh:
    d = unit(sub(b, a))
    x, y, _ = basis(d)
    return box_mesh(mix(a, b, 0.5), (width, depth if depth is not None else width, length(sub(b, a))), (x, y, d))


def sphere_mesh(center: Vec3, radius: Vec3, segments: int = 16, rings: int = 8) -> Mesh:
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


def torus_mesh(center: Vec3, major: float, minor: float, axis: Vec3 = (0.0, 0.0, 1.0),
               segments: int = 24, sides: int = 6) -> Mesh:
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


def rounded_prism_mesh(center: Vec3, width: float, height: float, depth: float,
                       radius: float, corner_segments: int = 6) -> Mesh:
    """Rounded rectangle in XY, extruded along Z; suitable for a standing phone."""
    radius = min(radius, width / 2, height / 2)
    corners = [(width / 2 - radius, height / 2 - radius, 0.0),
               (-width / 2 + radius, height / 2 - radius, math.pi / 2),
               (-width / 2 + radius, -height / 2 + radius, math.pi),
               (width / 2 - radius, -height / 2 + radius, 3 * math.pi / 2)]
    outline: list[Vec3] = []
    for cx, cy, start in corners:
        for j in range(corner_segments + 1):
            t = start + (math.pi / 2) * j / corner_segments
            outline.append((cx + radius * math.cos(t), cy + radius * math.sin(t), 0.0))
    # Remove duplicated corner endpoints while preserving CCW order.
    poly: list[Vec3] = []
    for p in outline:
        if not poly or length(sub(p, poly[-1])) > 1e-9:
            poly.append(p)
    if length(sub(poly[0], poly[-1])) < 1e-9:
        poly.pop()
    front = [add(center, (p[0], p[1], depth / 2)) for p in poly]
    back = [add(center, (p[0], p[1], -depth / 2)) for p in poly]
    mesh = Mesh()
    cf = mesh.vertex(add(center, (0.0, 0.0, depth / 2)), (0.0, 0.0, 1.0))
    cb = mesh.vertex(add(center, (0.0, 0.0, -depth / 2)), (0.0, 0.0, -1.0))
    base = len(mesh.positions)
    for p in poly:
        mesh.vertex(add(center, (p[0], p[1], depth / 2)), (0.0, 0.0, 1.0))
    for p in poly:
        mesh.vertex(add(center, (p[0], p[1], -depth / 2)), (0.0, 0.0, -1.0))
    for i in range(len(poly)):
        j = (i + 1) % len(poly)
        mesh.indices.extend(((cf, base + i, base + j), (cb, base + len(poly) + j, base + len(poly) + i)))
        edge = sub(front[j], front[i])
        n = unit((edge[1], -edge[0], 0.0))
        mesh.face((back[i], back[j], front[j], front[i]), n)
    return mesh


def paraboloid_mesh(center: Vec3, diameter: float, focal_length: float,
                    segments: int = 48, rings: int = 10, thickness: float = 0.025) -> Mesh:
    """Double-sided paraboloid opening along +Z; vertex at center, focus at +f."""
    radius = diameter / 2
    mesh = Mesh()
    for side in (1, -1):
        offset = -thickness if side == -1 else 0.0
        c = len(mesh.positions)
        mesh.vertex(add(center, (0.0, 0.0, offset)), (0.0, 0.0, float(side)))
        for j in range(1, rings + 1):
            r = radius * j / rings
            z = r * r / (4 * focal_length) + offset
            for i in range(segments):
                t = TAU * i / segments
                x, y = r * math.cos(t), r * math.sin(t)
                n = unit((-x / (2 * focal_length), -y / (2 * focal_length), float(side)))
                mesh.vertex(add(center, (x, y, z)), n)
        for j in range(rings):
            inner_start = c + 1 + (j - 1) * segments if j > 0 else c
            outer_start = c + 1 + j * segments
            for i in range(segments):
                k = (i + 1) % segments
                if j == 0:
                    tri = (c, outer_start + i, outer_start + k)
                else:
                    tri = (inner_start + i, outer_start + i, outer_start + k)
                    tri2 = (inner_start + i, outer_start + k, inner_start + k)
                    mesh.indices.append(tri2 if side == 1 else tuple(reversed(tri2)))
                mesh.indices.append(tri if side == 1 else tuple(reversed(tri)))
    front_rim = 1 + rings * segments
    back_rim = front_rim + 1 + (rings - 1) * segments
    for i in range(segments):
        k = (i + 1) % segments
        mesh.indices.extend(((front_rim + i, back_rim + i, back_rim + k),
                             (front_rim + i, back_rim + k, front_rim + k)))
    return mesh


PALETTE = {
    "ivory": ((0.86, 0.88, 0.86, 1.0), 0.12, 0.58, False),
    "white": ((0.95, 0.95, 0.91, 1.0), 0.05, 0.5, False),
    "graphite": ((0.075, 0.09, 0.105, 1.0), 0.45, 0.38, False),
    "black": ((0.018, 0.023, 0.028, 1.0), 0.1, 0.62, False),
    "steel": ((0.42, 0.48, 0.52, 1.0), 0.78, 0.27, False),
    "aluminum": ((0.7, 0.75, 0.78, 1.0), 0.72, 0.3, False),
    "navy": ((0.035, 0.14, 0.24, 1.0), 0.38, 0.34, False),
    "blue": ((0.05, 0.36, 0.62, 1.0), 0.4, 0.28, False),
    "glass": ((0.04, 0.22, 0.3, 0.58), 0.62, 0.12, False),
    "screen": ((0.025, 0.12, 0.19, 1.0), 0.25, 0.18, True),
    "cyan": ((0.05, 0.7, 0.78, 1.0), 0.2, 0.25, True),
    "green": ((0.18, 0.78, 0.35, 1.0), 0.1, 0.3, True),
    "amber": ((0.96, 0.52, 0.08, 1.0), 0.15, 0.34, True),
    "red": ((0.72, 0.08, 0.055, 1.0), 0.15, 0.42, False),
    "copper": ((0.62, 0.3, 0.11, 1.0), 0.75, 0.3, False),
    "wood": ((0.25, 0.145, 0.075, 1.0), 0.0, 0.72, False),
    "rubber": ((0.035, 0.04, 0.043, 1.0), 0.0, 0.9, False),
    "lens": ((0.025, 0.055, 0.12, 1.0), 0.85, 0.08, True),
}


@dataclass
class Part:
    component: str
    mesh: Mesh
    material: str
    extra: dict = field(default_factory=dict)


class Model:
    def __init__(self, name: str, target_height: float, description: str):
        self.name = name
        self.target_height = target_height
        self.description = description
        self.parts: list[Part] = []
        self.source: dict = {}
        self.material_keys: list[str] = []

    def material(self, key: str) -> str:
        if key not in PALETTE:
            raise KeyError(key)
        if key not in self.material_keys:
            self.material_keys.append(key)
        return key

    def add(self, component: str, mesh: Mesh, material: str = "ivory", **extra) -> None:
        self.parts.append(Part(component, mesh, self.material(material), extra))

    def box(self, component: str, center: Vec3, size: Vec3, material: str = "ivory", **extra) -> None:
        self.add(component, box_mesh(center, size), material, **extra)

    def cylinder(self, component: str, a: Vec3, b: Vec3, radius: float, material: str = "steel",
                 segments: int = 16, caps: bool = True, radius_b: float | None = None, **extra) -> None:
        self.add(component, cylinder_mesh(a, b, radius, segments, caps, radius_b), material, **extra)

    def beam(self, component: str, a: Vec3, b: Vec3, width: float, material: str = "steel",
             depth: float | None = None, **extra) -> None:
        self.add(component, beam_mesh(a, b, width, depth), material, **extra)

    def normalize(self) -> None:
        all_points = [p for part in self.parts for p in part.mesh.positions]
        min_y = min(p[1] for p in all_points)
        max_y = max(p[1] for p in all_points)
        min_x, max_x = min(p[0] for p in all_points), max(p[0] for p in all_points)
        min_z, max_z = min(p[2] for p in all_points), max(p[2] for p in all_points)
        scale = self.target_height / (max_y - min_y)
        cx, cz = (min_x + max_x) / 2, (min_z + max_z) / 2
        for part in self.parts:
            part.mesh.positions = [((p[0] - cx) * scale, (p[1] - min_y) * scale, (p[2] - cz) * scale)
                                   for p in part.mesh.positions]
        self.source["demo_normalization"] = {
            "target_height_m": self.target_height,
            "uniform_scale": scale,
            "source_height_m": max_y - min_y,
            "base_footprint_centered": True,
        }

    def validate(self) -> dict:
        if not self.parts:
            raise ValueError(f"{self.name}: no parts")
        triangles = sum(p.mesh.triangles for p in self.parts)
        if triangles > 8000:
            raise ValueError(f"{self.name}: {triangles} triangles exceeds 8000")
        names = [p.component for p in self.parts]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.name}: component names must be unique")
        for part in self.parts:
            m = part.mesh
            if len(m.positions) != len(m.normals) or not m.indices:
                raise ValueError(f"{self.name}/{part.component}: invalid mesh arrays")
            if any(not math.isfinite(v) for p in m.positions for v in p):
                raise ValueError(f"{self.name}/{part.component}: non-finite position")
            if any(not math.isfinite(v) for n in m.normals for v in n):
                raise ValueError(f"{self.name}/{part.component}: non-finite normal")
            if any(i < 0 or i >= len(m.positions) for tri in m.indices for i in tri):
                raise ValueError(f"{self.name}/{part.component}: index out of range")
        ys = [p[1] for part in self.parts for p in part.mesh.positions]
        if abs(min(ys)) > 1e-6 or not 2.0 <= max(ys) <= 3.0:
            raise ValueError(f"{self.name}: invalid normalized Y range {min(ys)}..{max(ys)}")
        return {"triangles": triangles, "components": len(names), "height_m": max(ys)}


def build_astronomical_telescope() -> Model:
    m = Model("astronomical-telescope", 2.45,
              "Generic 70 mm / 400 mm f/5.7-inspired refractor on an alt-az tripod; schematic proportions.")
    m.source.update({"inspiration": "70 mm aperture, 400 mm focal length, f/5.7", "schematic": True})
    cy, front, rear = 1.55, 0.20, -0.20
    m.add("optical-tube", tube_mesh((0, cy, rear), (0, cy, front), 0.07, 0.062, 32), "navy")
    m.add("objective-cell", tube_mesh((0, cy, front - 0.012), (0, cy, front + 0.012), 0.076, 0.062, 32), "graphite")
    m.cylinder("objective-lens", (0, cy, front + 0.006), (0, cy, front + 0.012), 0.0615, "glass", 32)
    for z, name in ((0.10, "tube-band-front"), (-0.10, "tube-band-rear")):
        m.add(name, torus_mesh((0, cy, z), 0.072, 0.006), "steel")
        m.box(name + "-clamp", (0, cy - 0.078, z), (0.035, 0.045, 0.026), "steel")
    m.cylinder("focuser-body", (0, cy, -0.27), (0, cy, -0.21), 0.036, "graphite", 20)
    m.cylinder("focuser-knob", (-0.052, cy - 0.012, -0.255), (-0.075, cy - 0.012, -0.255), 0.018, "rubber", 16)
    m.box("diagonal", (0, cy + 0.012, -0.292), (0.075, 0.075, 0.07), "aluminum")
    m.cylinder("eyepiece-barrel", (0, cy + 0.03, -0.292), (0, cy + 0.13, -0.292), 0.021, "graphite", 20)
    m.cylinder("eyepiece", (0, cy + 0.13, -0.292), (0, cy + 0.18, -0.292), 0.027, "rubber", 20)
    m.cylinder("finder-tube", (0, cy + 0.225, -0.105), (0, cy + 0.225, 0.115), 0.019, "ivory", 20)
    m.cylinder("finder-objective", (0, cy + 0.225, 0.108), (0, cy + 0.225, 0.12), 0.016, "glass", 20)
    for z in (-0.06, 0.06):
        m.box("finder-bracket-" + ("front" if z > 0 else "rear"), (0, cy + 0.105, z), (0.026, 0.16, 0.018), "steel")
    m.cylinder("alt-az-pier", (0, 0.91, 0), (0, 1.17, 0), 0.055, "aluminum", 20)
    m.cylinder("azimuth-bearing", (0, 1.15, 0), (0, 1.23, 0), 0.11, "graphite", 24)
    m.box("altaz-fork-crossbar", (0, 1.22, 0), (0.34, 0.06, 0.14), "aluminum")
    for side in (-1, 1):
        x = side * 0.145
        m.box("altaz-fork-" + ("left" if side < 0 else "right"), (x, 1.39, 0), (0.045, 0.36, 0.095), "aluminum")
    m.cylinder("altitude-axle", (-0.19, cy, 0), (0.19, cy, 0), 0.035, "steel", 20)
    m.cylinder("altitude-knob", (0.19, cy, 0), (0.23, cy, 0), 0.043, "rubber", 16)
    m.beam("pan-handle", (0.08, 1.18, -0.05), (0.34, 1.03, -0.25), 0.022, "steel")
    m.cylinder("pan-handle-grip", (0.31, 1.05, -0.23), (0.40, 0.98, -0.29), 0.025, "rubber", 16)
    m.cylinder("tripod-hub", (0, 0.82, 0), (0, 1.00, 0), 0.095, "graphite", 20)
    for i, angle in enumerate((math.pi / 2, math.pi / 2 + TAU / 3, math.pi / 2 + 2 * TAU / 3)):
        foot = (0.53 * math.cos(angle), 0.045, 0.53 * math.sin(angle))
        top = (0.065 * math.cos(angle), 0.90, 0.065 * math.sin(angle))
        m.beam(f"tripod-leg-{i + 1}", top, foot, 0.038, "aluminum")
        brace = (0.30 * math.cos(angle), 0.43, 0.30 * math.sin(angle))
        m.beam(f"tripod-brace-{i + 1}", (0, 0.70, 0), brace, 0.018, "steel")
        m.box(f"tripod-foot-{i + 1}", (foot[0], 0.018, foot[2]), (0.085, 0.036, 0.075), "rubber")
    m.normalize()
    return m


def build_yagi_antenna() -> Model:
    m = Model("yagi-antenna", 2.35,
              "Generic 2 m-band Yagi layout with transverse elements, gamma match and coax; schematic only.")
    m.source.update({"band_inspiration": "2 m", "element_axis": "X", "boom_axis": "Z", "schematic": True})
    m.cylinder("mast", (0, 0, 0), (0, 1.52, 0), 0.025, "aluminum", 20)
    m.cylinder("mast-base", (0, 0, 0), (0, 0.10, 0), 0.065, "graphite", 20)
    m.box("mast-mounting-plate", (0, 1.43, 0), (0.12, 0.16, 0.09), "steel")
    m.beam("boom", (0, 1.52, -0.58), (0, 1.52, 0.58), 0.032, "aluminum", 0.038)
    elements = [("reflector", 0.50, 1.04), ("driven-element", 0.20, 0.96),
                ("director-1", -0.08, 0.86), ("director-2", -0.31, 0.79), ("director-3", -0.52, 0.73)]
    for name, z, span in elements:
        if name == "driven-element":
            gap = 0.028
            m.cylinder("driven-element-left", (-span / 2, 1.52, z), (-gap, 1.52, z), 0.009, "copper", 12)
            m.cylinder("driven-element-right", (gap, 1.52, z), (span / 2, 1.52, z), 0.009, "copper", 12)
            m.box("driven-element-insulator", (0, 1.52, z), (0.075, 0.065, 0.05), "ivory")
        else:
            m.cylinder(name, (-span / 2, 1.52, z), (span / 2, 1.52, z), 0.009, "aluminum", 12)
        m.box(name + "-boom-clamp", (0, 1.52, z), (0.052, 0.052, 0.035), "graphite")
    m.beam("gamma-match-rod", (-0.25, 1.585, 0.255), (0.25, 1.585, 0.255), 0.012, "copper")
    m.beam("gamma-match-short", (-0.25, 1.585, 0.255), (-0.25, 1.52, 0.20), 0.012, "copper")
    m.box("gamma-match-block", (0.25, 1.53, 0.235), (0.035, 0.035, 0.08), "graphite")
    coax_points = [(0.25, 1.52, 0.22), (0.08, 1.40, 0.12), (0.045, 1.15, 0.025), (0.035, 0.35, 0.02), (0.08, 0.08, 0.05)]
    for i, (a, b) in enumerate(zip(coax_points, coax_points[1:])):
        m.cylinder(f"coax-segment-{i + 1}", a, b, 0.008, "black", 10)
    m.box("coax-connector", (0.25, 1.515, 0.21), (0.03, 0.035, 0.05), "steel")
    m.normalize()
    return m


def build_radio_station() -> Model:
    m = Model("radio-station", 2.40,
              "Static desktop/rack radio station with transceiver controls, microphone, speakers, antenna and safety indications.")
    m.source.update({"static": True, "schematic": True})
    m.box("desk-top", (0, 0.74, 0), (1.25, 0.065, 0.68), "wood")
    for i, (x, z) in enumerate(((-0.53, -0.25), (0.53, -0.25), (-0.53, 0.25), (0.53, 0.25))):
        m.box(f"desk-leg-{i + 1}", (x, 0.365, z), (0.055, 0.73, 0.055), "graphite")
    m.box("equipment-rack", (-0.37, 1.23, -0.20), (0.40, 0.98, 0.43), "graphite")
    for y in (0.90, 1.18, 1.46):
        m.box(f"rack-shelf-{y:.2f}", (-0.37, y, -0.195), (0.35, 0.035, 0.39), "steel")
        m.box(f"rack-unit-{y:.2f}", (-0.37, y + 0.11, 0.025), (0.32, 0.14, 0.025), "aluminum")
        m.cylinder(f"rack-knob-{y:.2f}", (-0.47, y + 0.11, 0.03), (-0.47, y + 0.11, 0.055), 0.023, "rubber", 12)
        m.cylinder(f"rack-indicator-{y:.2f}", (-0.29, y + 0.11, 0.03), (-0.29, y + 0.11, 0.052), 0.009, "green", 10)
    m.box("transceiver", (0.10, 0.94, 0.055), (0.52, 0.20, 0.34), "graphite")
    m.box("transceiver-faceplate", (0.10, 0.94, 0.232), (0.49, 0.175, 0.018), "aluminum")
    m.box("tuning-display", (0.015, 1.005, 0.246), (0.20, 0.047, 0.012), "screen")
    m.cylinder("tuning-dial", (-0.145, 0.955, 0.25), (-0.145, 0.955, 0.285), 0.041, "rubber", 24)
    m.cylinder("tuning-dial-cap", (-0.145, 0.955, 0.285), (-0.145, 0.955, 0.289), 0.027, "steel", 20)
    for i, x in enumerate((0.14, 0.245)):
        m.cylinder(f"control-knob-{i + 1}", (x, 0.94, 0.25), (x, 0.94, 0.284), 0.027, "rubber", 16)
    for row in range(4):
        for col in range(5):
            x, y = -0.17 + col * 0.023, 0.885 + row * 0.021
            m.cylinder(f"speaker-grille-{row + 1}-{col + 1}", (x, y, 0.246), (x, y, 0.251), 0.006, "black", 8)
    m.cylinder("microphone-base", (0.46, 0.785, 0.13), (0.46, 0.82, 0.13), 0.045, "rubber", 16)
    m.beam("microphone-stem", (0.46, 0.81, 0.13), (0.43, 1.02, 0.16), 0.018, "steel")
    m.cylinder("microphone-capsule", (0.425, 1.00, 0.16), (0.39, 1.16, 0.18), 0.033, "graphite", 16, radius_b=0.025)
    m.add("microphone-grille", torus_mesh((0.40, 1.12, 0.177), 0.027, 0.004, (0.2, 0.9, 0.1)), "steel")
    for side in (-1, 1):
        x = side * 0.51
        label = "left" if side < 0 else "right"
        m.box(f"monitor-speaker-{label}", (x, 0.94, -0.055), (0.23, 0.32, 0.22), "graphite")
        m.cylinder(f"monitor-cone-{label}", (x, 0.92, 0.06), (x, 0.92, 0.068), 0.072, "rubber", 24)
        m.cylinder(f"monitor-tweeter-{label}", (x, 1.055, 0.06), (x, 1.055, 0.068), 0.025, "black", 16)
    m.box("antenna-base", (0.48, 0.80, -0.25), (0.10, 0.06, 0.10), "steel")
    m.cylinder("whip-antenna-lower", (0.48, 0.82, -0.25), (0.48, 1.55, -0.25), 0.010, "aluminum", 12, radius_b=0.006)
    m.cylinder("whip-antenna-upper", (0.48, 1.55, -0.25), (0.48, 2.28, -0.25), 0.006, "aluminum", 12, radius_b=0.002)
    m.add("whip-antenna-tip", sphere_mesh((0.48, 2.28, -0.25), (0.006, 0.009, 0.006), 10, 5), "black")
    feed = [(0.30, 0.88, -0.12), (0.40, 0.80, -0.20), (0.48, 0.80, -0.25)]
    for i, (a, b) in enumerate(zip(feed, feed[1:])):
        m.cylinder(f"feedline-{i + 1}", a, b, 0.010, "black", 10)
    m.box("power-supply", (0.38, 0.825, 0.25), (0.17, 0.07, 0.12), "graphite")
    m.add("power-indicator", sphere_mesh((0.42, 0.827, 0.315), (0.009, 0.009, 0.004), 10, 5), "green")
    m.beam("power-cord", (0.30, 0.80, 0.25), (0.10, 0.78, 0.30), 0.009, "black")
    m.cylinder("grounding-rod", (0.69, 0, 0.31), (0.69, 0.53, 0.31), 0.009, "copper", 10)
    m.beam("grounding-conductor", (0.45, 0.80, 0.25), (0.69, 0.49, 0.31), 0.007, "copper")
    for i, width in enumerate((0.12, 0.08, 0.04)):
        m.box(f"grounding-indication-{i + 1}", (0.69, 0.40 - i * 0.025, 0.31), (width, 0.009, 0.009), "copper")
    m.normalize()
    return m


def build_phone() -> Model:
    m = Model("phone", 2.664,
              "Generic modern smartphone; source proportions 148 x 72 x 8 mm, enlarged uniformly for spatial demo.")
    m.source.update({"source_dimensions_mm": {"width": 72.0, "height": 148.0, "depth": 8.0},
                     "demo_enlargement": 18.0, "generic_unbranded": True})
    w, h, d, r = 0.072, 0.148, 0.008, 0.009
    m.add("rounded-body", rounded_prism_mesh((0, h / 2, 0), w, h, d, r, 8), "graphite",
          source_dimensions_mm={"width": 72, "height": 148, "depth": 8})
    m.add("display", rounded_prism_mesh((0, h / 2 - 0.001, d / 2 + 0.00035), 0.064, 0.134, 0.0006, 0.0065, 8), "screen")
    m.box("display-accent-top", (0, 0.133, d / 2 + 0.00072), (0.045, 0.003, 0.0003), "cyan")
    m.box("display-accent-card", (0, 0.074, d / 2 + 0.00072), (0.050, 0.036, 0.0003), "blue")
    m.box("display-accent-line", (0, 0.060, d / 2 + 0.00076), (0.036, 0.002, 0.0003), "ivory")
    m.add("front-camera", sphere_mesh((-0.023, 0.136, d / 2 + 0.0008), (0.0025, 0.0025, 0.0008), 12, 6), "lens")
    m.add("camera-sensor-housing", rounded_prism_mesh((-0.021, 0.112, -d / 2 - 0.0006), 0.030, 0.039, 0.0016, 0.009, 8), "graphite")
    cameras = [(-0.027, 0.121), (-0.013, 0.121), (-0.027, 0.103)]
    for i, (x, y) in enumerate(cameras):
        name = f"rear-camera-{i + 1}"
        m.cylinder(name + "-ring", (x, y, -d / 2 - 0.0014), (x, y, -d / 2 - 0.0030), 0.0062, "steel", 20)
        m.cylinder(name + "-lens", (x, y, -d / 2 - 0.0030), (x, y, -d / 2 - 0.0036), 0.0047, "lens", 20)
    m.cylinder("rear-flash", (-0.012, 0.102, -d / 2 - 0.0014), (-0.012, 0.102, -d / 2 - 0.0024), 0.0031, "white", 16)
    for side in (-1, 1):
        x = side * (w / 2 + 0.0007)
        label = "left" if side < 0 else "right"
        m.box(f"side-button-{label}", (x, 0.092, 0), (0.0016, 0.019 if side < 0 else 0.026, 0.0035), "steel")
    m.box("usb-c-port", (0, 0.00045, 0), (0.010, 0.0009, 0.0038), "black")
    for i, x in enumerate((-0.020, -0.016, -0.012, 0.014, 0.018, 0.022)):
        m.cylinder(f"speaker-hole-{i + 1}", (x, 0.0003, 0), (x, 0.0010, 0), 0.00075, "black", 8)
    m.cylinder("mic-hole", (0.027, 0.0003, 0), (0.027, 0.0010, 0), 0.00065, "black", 8)
    m.normalize()
    return m


def build_parabolic_antenna() -> Model:
    diameter, focal = 1.8, 0.65
    depth = diameter * diameter / (16 * focal)
    center = (0.0, 1.32, 0.0)
    m = Model("parabolic-antenna", 2.45,
              "Prime-focus parabolic antenna with feed at the focus, supports and elevation/azimuth pedestal; schematic only.")
    m.source.update({"diameter_m": diameter, "focal_length_m": focal, "rim_depth_m": depth,
                     "rim_depth_formula": "h = D^2 / (16 f)", "feed_location": "prime focus at z=f from vertex",
                     "schematic": True})
    m.add("paraboloid-reflector", paraboloid_mesh(center, diameter, focal, 48, 10, 0.025), "ivory",
          diameter_m=diameter, focal_length_m=focal, rim_depth_m=depth)
    m.add("reflector-rim", torus_mesh((0, center[1], depth), diameter / 2, 0.018), "aluminum")
    m.cylinder("azimuth-base", (0, 0, 0), (0, 0.14, 0), 0.28, "graphite", 32)
    m.cylinder("azimuth-bearing", (0, 0.14, 0), (0, 0.24, 0), 0.22, "steel", 28)
    m.box("pedestal", (0, 0.42, -0.06), (0.19, 0.44, 0.24), "aluminum")
    for side in (-1, 1):
        x = side * 0.43
        m.beam("elevation-yoke-" + ("left" if side < 0 else "right"), (x, 0.22, -0.03), (x, 1.32, 0), 0.07, "aluminum", 0.10)
    m.cylinder("elevation-axle", (-0.52, 1.32, 0), (0.52, 1.32, 0), 0.055, "steel", 20)
    m.cylinder("elevation-wheel", (0.53, 1.32, 0), (0.58, 1.32, 0), 0.105, "graphite", 24)
    m.beam("elevation-actuator", (0, 0.26, -0.22), (0, 1.18, -0.13), 0.045, "steel")
    for i in range(4):
        t = math.pi / 4 + i * math.pi / 2
        rim = (0.80 * math.cos(t), center[1] + 0.80 * math.sin(t), depth)
        feed = (0.04 * math.cos(t), center[1] + 0.04 * math.sin(t), focal - 0.065)
        m.beam(f"feed-support-{i + 1}", rim, feed, 0.014, "steel")
    focus = (0, center[1], focal)
    m.cylinder("feed-horn", (0, center[1], focal - 0.105), (0, center[1], focal), 0.055, "aluminum", 24, radius_b=0.035,
               aperture_from_vertex_m=focal)
    m.cylinder("lnb", (0, center[1], focal - 0.17), (0, center[1], focal - 0.085), 0.043, "white", 20)
    m.box("waveguide-receiver", (0, center[1] - 0.045, 0.09), (0.12, 0.11, 0.22), "graphite")
    m.beam("receiver-brace", (0, center[1] - 0.12, 0.12), (0, center[1] - 0.36, -0.02), 0.025, "steel")
    m.normalize()
    return m


def build_radio_telescope() -> Model:
    diameter, focal = 12.0, 4.2
    depth = diameter * diameter / (16 * focal)
    center = (0.0, 6.45, 0.0)
    sub_z, sub_radius = 3.20, 0.62
    m = Model("radio-telescope", 2.70,
              "Generic 10--20 m-class Cassegrain-inspired radio telescope; not a replica of a named observatory.")
    m.source.update({"class_inspiration_m": "10--20", "diameter_m": diameter, "focal_length_m": focal,
                     "rim_depth_m": depth, "rim_depth_formula": "h = D^2 / (16 f)",
                     "layout": "Cassegrain-inspired schematic; primary focus is not occupied by the feed",
                     "schematic": True, "named_observatory_replica": False})
    m.add("primary-reflector", paraboloid_mesh(center, diameter, focal, 56, 14, 0.12), "ivory",
          diameter_m=diameter, focal_length_m=focal, rim_depth_m=depth)
    m.add("reflector-rim", torus_mesh((0, center[1], depth), diameter / 2, 0.07), "aluminum")
    for i in range(12):
        t = i * TAU / 12
        outer = (5.92 * math.cos(t), center[1] + 5.92 * math.sin(t), 5.92 ** 2 / (4 * focal) - 0.10)
        inner = (0.60 * math.cos(t), center[1] + 0.60 * math.sin(t), -0.32)
        m.beam(f"backup-rib-{i + 1}", inner, outer, 0.075, "steel", 0.11)
    for radius in (2.0, 4.0):
        m.add(f"backup-ring-{radius:.0f}", torus_mesh((0, center[1], radius * radius / (4 * focal) - 0.24), radius, 0.055), "steel")
    m.box("receiver-cabin", (0, center[1], -1.00), (1.45, 1.60, 1.55), "white")
    m.box("receiver-cabin-panel", (0, center[1], -1.80), (1.10, 1.20, 0.035), "graphite")
    m.cylinder("receiver-feed-horn", (0, center[1], -0.12), (0, center[1], 0.20), 0.16, "copper", 20, radius_b=0.10)
    m.add("subreflector", cylinder_mesh((0, center[1], sub_z - 0.055), (0, center[1], sub_z + 0.055), sub_radius, 40, caps=True, radius_b=sub_radius * 0.92), "aluminum",
          position_from_vertex_m=sub_z)
    for i in range(4):
        t = math.pi / 4 + i * math.pi / 2
        rim = (5.55 * math.cos(t), center[1] + 5.55 * math.sin(t), 5.55 ** 2 / (4 * focal))
        sub = (sub_radius * 0.85 * math.cos(t), center[1] + sub_radius * 0.85 * math.sin(t), sub_z)
        m.beam(f"subreflector-support-{i + 1}", rim, sub, 0.065, "steel")
        back = (2.0 * math.cos(t), center[1] + 2.0 * math.sin(t), -0.55)
        m.beam(f"receiver-cabin-support-{i + 1}", back, rim, 0.085, "steel")
    m.cylinder("azimuth-foundation", (0, 0, 0), (0, 0.38, 0), 1.30, "graphite", 40)
    m.cylinder("azimuth-bearing", (0, 0.38, 0), (0, 0.62, 0), 1.02, "steel", 36)
    m.box("altaz-tower", (0, 2.65, -0.25), (0.92, 4.15, 1.05), "aluminum")
    for side in (-1, 1):
        x = side * 1.20
        m.beam("elevation-fork-" + ("left" if side < 0 else "right"), (x, 4.65, -0.15), (x, 6.45, 0), 0.34, "aluminum", 0.45)
    m.cylinder("altitude-axle", (-1.48, 6.45, 0), (1.48, 6.45, 0), 0.22, "steel", 24)
    m.beam("counterweight-arm", (-2.65, 6.05, -1.65), (2.65, 6.05, -1.65), 0.24, "steel", 0.30)
    m.beam("counterweight-link", (0, 6.30, -0.70), (0, 6.05, -1.65), 0.22, "steel")
    for side in (-1, 1):
        x = side * 2.45
        m.box("counterweight-" + ("left" if side < 0 else "right"), (x, 6.05, -1.65), (0.65, 0.90, 0.80), "graphite")
        m.beam("elevation-actuator-" + ("left" if side < 0 else "right"), (side * 0.62, 2.0, -0.60),
               (side * 1.55, 5.30, -0.70), 0.18, "steel")
    m.normalize()
    return m


BUILDERS = [build_astronomical_telescope, build_yagi_antenna, build_radio_station,
            build_phone, build_parabolic_antenna, build_radio_telescope]


def pad(data: bytes, alignment: int = 4) -> bytes:
    return data + b"\x00" * ((-len(data)) % alignment)


def quantized(values: Iterable[float]) -> bytes:
    return struct.pack("<" + "f" * len(values), *values)


def glb_bytes(model: Model) -> bytes:
    binary = bytearray()
    accessors: list[dict] = []
    buffer_views: list[dict] = []
    meshes: list[dict] = []
    nodes: list[dict] = []
    material_indices = {key: i for i, key in enumerate(model.material_keys)}
    for pi, part in enumerate(model.parts):
        mesh = part.mesh
        pos_values = [v for p in mesh.positions for v in p]
        normal_values = [v for n in mesh.normals for v in n]
        index_values = [i for tri in mesh.indices for i in tri]
        pos_data = quantized(pos_values)
        normal_data = quantized(normal_values)
        component_type = 5123 if len(mesh.positions) <= 65535 else 5125
        index_data = struct.pack("<" + ("H" if component_type == 5123 else "I") * len(index_values), *index_values)
        primitive = {"attributes": {}, "indices": 0, "material": material_indices[part.material], "mode": 4}
        for attr_name, data, target, component_count, component_code in (
                ("POSITION", pos_data, 34962, 3, 5126),
                ("NORMAL", normal_data, 34962, 3, 5126),
                ("INDICES", index_data, 34963, 1, component_type)):
            while len(binary) % 4:
                binary.append(0)
            offset = len(binary)
            binary.extend(data)
            view_index = len(buffer_views)
            buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
            accessor_index = len(accessors)
            bytes_per_component = 2 if component_code == 5123 else 4
            accessor = {"bufferView": view_index, "componentType": component_code,
                        "count": len(data) // (bytes_per_component * component_count),
                        "type": "VEC3" if component_count == 3 else "SCALAR"}
            if attr_name == "POSITION":
                mins = [min(p[k] for p in mesh.positions) for k in range(3)]
                maxs = [max(p[k] for p in mesh.positions) for k in range(3)]
                accessor.update({"min": mins, "max": maxs})
            accessors.append(accessor)
            if attr_name == "INDICES":
                primitive["indices"] = accessor_index
            else:
                primitive["attributes"][attr_name] = accessor_index
        meshes.append({"name": part.component, "primitives": [primitive]})
        extra = {"component": part.component, "schematic": True, **part.extra}
        nodes.append({"name": part.component, "mesh": pi, "extras": extra})
    materials = []
    for key in model.material_keys:
        color, metallic, roughness, emissive = PALETTE[key]
        material = {"name": key,
                    "pbrMetallicRoughness": {"baseColorFactor": list(color), "metallicFactor": metallic, "roughnessFactor": roughness},
                    "doubleSided": True}
        if emissive:
            material["emissiveFactor"] = [color[0] * 0.65, color[1] * 0.65, color[2] * 0.65]
        if color[3] < 1.0:
            material["alphaMode"] = "BLEND"
        materials.append(material)
    document = {
        "asset": {"version": "2.0", "generator": "MBDSDR stdlib procedural GLB writer", "copyright": LICENSE},
        "scene": 0,
        "scenes": [{"name": model.name, "nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(binary)}],
        "extras": {"name": model.name, "description": model.description, "usage": USAGE,
                   "coordinate_system": COORDINATES, "generator": GENERATOR,
                   "scientific_boundary": "Educational schematic only; no exact RF or optical performance is represented.",
                   **model.source},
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


def verify_glb(data: bytes, expected_name: str) -> dict:
    doc, binary = parse_glb(data)
    if doc["asset"]["version"] != "2.0" or len(doc["buffers"]) != 1:
        raise ValueError("not a self-contained GLB 2.0")
    if doc["buffers"][0]["byteLength"] > len(binary):
        raise ValueError("buffer overrun")
    if any("uri" in key for key in doc.get("buffers", []) + doc.get("images", [])):
        raise ValueError("external URI found")
    if doc.get("images"):
        raise ValueError("unexpected texture/image")
    component_sizes = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
    component_counts = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
    for accessor in doc["accessors"]:
        view = doc["bufferViews"][accessor["bufferView"]]
        size = component_sizes[accessor["componentType"]] * component_counts[accessor["type"]]
        expected = accessor["count"] * size
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        if start + expected > view.get("byteOffset", 0) + view["byteLength"]:
            raise ValueError("accessor exceeds bufferView")
    triangle_count = 0
    all_positions: list[Vec3] = []
    for mesh in doc["meshes"]:
        for primitive in mesh["primitives"]:
            index_acc = doc["accessors"][primitive["indices"]]
            pos_acc = doc["accessors"][primitive["attributes"]["POSITION"]]
            nrm_acc = doc["accessors"][primitive["attributes"]["NORMAL"]]
            triangle_count += index_acc["count"] // 3
            if pos_acc["count"] != nrm_acc["count"]:
                raise ValueError("position/normal count mismatch")
            view = doc["bufferViews"][pos_acc["bufferView"]]
            start = view.get("byteOffset", 0) + pos_acc.get("byteOffset", 0)
            positions = struct.unpack_from("<" + "f" * (pos_acc["count"] * 3), binary, start)
            all_positions.extend(zip(positions[0::3], positions[1::3], positions[2::3]))
            index_view = doc["bufferViews"][index_acc["bufferView"]]
            index_start = index_view.get("byteOffset", 0) + index_acc.get("byteOffset", 0)
            code = "H" if index_acc["componentType"] == 5123 else "I"
            indices = struct.unpack_from("<" + code * index_acc["count"], binary, index_start)
            if min(indices) < 0 or max(indices) >= pos_acc["count"]:
                raise ValueError("index outside POSITION range")
            normal_view = doc["bufferViews"][nrm_acc["bufferView"]]
            normal_start = normal_view.get("byteOffset", 0) + nrm_acc.get("byteOffset", 0)
            normals = struct.unpack_from("<" + "f" * (nrm_acc["count"] * 3), binary, normal_start)
            if any(abs(math.sqrt(sum(v * v for v in normals[i:i + 3])) - 1.0) > 2e-5 for i in range(0, len(normals), 3)):
                raise ValueError("non-unit normal")
            if index_acc["count"] % 3:
                raise ValueError("non-triangle index count")
    if triangle_count > 8000:
        raise ValueError("triangle budget exceeded")
    min_y, max_y = min(p[1] for p in all_positions), max(p[1] for p in all_positions)
    min_x, max_x = min(p[0] for p in all_positions), max(p[0] for p in all_positions)
    min_z, max_z = min(p[2] for p in all_positions), max(p[2] for p in all_positions)
    if abs(min_y) > 1e-6 or not 2.0 <= max_y <= 3.0:
        raise ValueError("Y normalization failed")
    if abs(min_x + max_x) > 1e-6 or abs(min_z + max_z) > 1e-6:
        raise ValueError("base footprint is not centered")
    if doc["extras"]["name"] != expected_name:
        raise ValueError("model name mismatch")
    return {"triangles": triangle_count, "nodes": len(doc["nodes"]), "materials": len(doc["materials"]),
            "min_y": min_y, "max_y": max_y, "self_contained": True}


def provenance(model: Model, data: bytes) -> dict:
    stats = verify_glb(data, model.name)
    actual_triangles = sum(part.mesh.triangles for part in model.parts)
    if stats["triangles"] != actual_triangles:
        raise ValueError(f"{model.name}: GLB accessor triangle count mismatch")
    return {
        "name": model.name,
        "generator": GENERATOR,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "triangles": stats["triangles"],
        "license_status": LICENSE,
        "usage": USAGE,
        "coordinate_system": COORDINATES,
        "components": [part.component for part in model.parts],
        "description": model.description,
        "source_parameters": model.source,
        "validation": {"glb_version": "2.0", "external_uris": False, "textures": False,
                       "base_min_y": stats["min_y"], "max_height_m": stats["max_y"],
                       "under_1_mib": len(data) < 1024 * 1024, "under_8000_triangles": stats["triangles"] <= 8000},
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
        glb_path = output / f"{model.name}.glb"
        prov_path = output / f"{model.name}.provenance.json"
        record = provenance(model, data)
        glb_path.write_bytes(data)
        prov_path.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        records.append({"name": model.name, "path": str(glb_path), "bytes": len(data),
                        "sha256": record["sha256"], "triangles": model_stats["triangles"],
                        "components": model_stats["components"], "max_height_m": model_stats["height_m"]})
    return records


def check(output: Path) -> list[dict]:
    records = []
    for builder in BUILDERS:
        model = builder()
        path = output / f"{model.name}.glb"
        prov_path = output / f"{model.name}.provenance.json"
        data = path.read_bytes()
        record = provenance(model, data)
        saved = json.loads(prov_path.read_text(encoding="utf-8"))
        for key in ("name", "generator", "sha256", "bytes", "triangles", "license_status", "usage",
                    "coordinate_system", "components", "description", "source_parameters"):
            if saved.get(key) != record[key]:
                raise ValueError(f"{model.name}: provenance mismatch in {key}")
        records.append({"name": model.name, "bytes": len(data), "sha256": record["sha256"],
                        "triangles": record["triangles"], "status": "valid"})
    return records


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--verify-repeat", action="store_true", help="generate twice in-process and compare all GLB/provenance hashes")
    parser.add_argument("--check", action="store_true", help="validate existing files and provenance without writing")
    args = parser.parse_args(argv)
    try:
        if args.verify_repeat and args.check:
            raise ValueError("--verify-repeat and --check are mutually exclusive")
        if args.check:
            records = check(args.output)
        else:
            first = generate(args.output)
            if args.verify_repeat:
                before = {r["name"]: (r["sha256"], hashlib.sha256((args.output / f"{r['name']}.provenance.json").read_bytes()).hexdigest()) for r in first}
                second = generate(args.output)
                after = {r["name"]: (r["sha256"], hashlib.sha256((args.output / f"{r['name']}.provenance.json").read_bytes()).hexdigest()) for r in second}
                if before != after:
                    raise ValueError("determinism check failed")
                records = [{**r, "hash_stable": True} for r in second]
            else:
                records = first
        for record in records:
            print(json.dumps(record, sort_keys=True))
        print(json.dumps({"status": "PASS", "models": len(records), "mode": "check" if args.check else "generate"}, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
