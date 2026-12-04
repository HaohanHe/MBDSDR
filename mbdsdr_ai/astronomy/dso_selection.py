# SPDX-License-Identifier: MIT
"""Deterministic LOD and candidate caps for desktop DSO layers."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Optional, Tuple

import numpy as np

from .dso import DSOCatalog, DSOEntry
from ..celestial_geometry import (
    GroundStation, azalt_from_vec_many, j2000_to_altaz_many,
    vec_from_azalt, vec_from_radec_many,
)
from ..skyengine.stars import extinction_delta_mag

FULL_DSO_MAX_CANDIDATES = 512
FULL_DSO_UNKNOWN_SIZE_MAG_MARGIN = 1.5
FULL_DSO_MIN_SIZE_PIXEL_FRACTION = 0.35
FULL_DSO_MIN_RADIUS_PX = 0.35
FULL_DSO_SUBPIXEL_MAG_MARGIN = 2.0
FULL_DSO_MAX_EXTINCTION_DM = 3.5


@dataclass(frozen=True)
class _CatalogArrays:
    entries: Tuple[DSOEntry, ...]
    vectors: np.ndarray
    magnitude: np.ndarray
    size_arcmin: np.ndarray


@dataclass(frozen=True)
class DSOSelection:
    entries: Tuple[DSOEntry, ...]
    az_deg: np.ndarray
    alt_deg: np.ndarray
    apparent_alt_deg: np.ndarray
    screen_x: np.ndarray
    screen_y: np.ndarray
    radius_px: np.ndarray
    effective_magnitude: np.ndarray
    considered: int
    matched_before_cap: int
    omitted: int
    magnitude_limit: float
    min_size_arcmin: float
    min_radius_px: float
    cap: int
    profile: str
    catalog_sha: str


@lru_cache(maxsize=2)
def _catalog_arrays(catalog: DSOCatalog) -> _CatalogArrays:
    entries = tuple(catalog)
    if not entries:
        return _CatalogArrays(
            entries, np.empty((0, 3), dtype=float),
            np.empty(0, dtype=float), np.empty(0, dtype=float))
    ra = np.asarray([entry.ra_deg for entry in entries], dtype=float)
    dec = np.asarray([entry.dec_deg for entry in entries], dtype=float)
    magnitude = np.asarray([
        np.nan if entry.magnitude is None else float(entry.magnitude)
        for entry in entries
    ], dtype=float)
    size = np.asarray([
        np.nan if entry.size_arcmin is None else float(entry.size_arcmin)
        for entry in entries
    ], dtype=float)
    return _CatalogArrays(
        entries=entries,
        vectors=vec_from_radec_many(ra, dec),
        magnitude=magnitude,
        size_arcmin=size,
    )


def _empty_selection(considered: int, magnitude_limit: float,
                     min_size: float, min_radius: float, cap: int,
                     profile: str, catalog_sha: str) -> DSOSelection:
    empty = np.empty(0, dtype=float)
    return DSOSelection(
        (), empty.copy(), empty.copy(), empty.copy(), empty.copy(),
        empty.copy(), empty.copy(), empty.copy(), considered, 0, 0,
        magnitude_limit, min_size, min_radius, cap, profile, catalog_sha)


def select_dso_candidates(
        catalog: DSOCatalog,
        station: GroundStation,
        jd_ut1: float,
        center_az_deg: float,
        center_alt_deg: float,
        fov_deg: float,
        limit_magnitude: float,
        viewport_short_px: float,
        *,
        full: bool = False,
        cap: Optional[int] = None,
        extinction_k: float = 0.0,
        apparent_alt_fn: Optional[Callable[[np.ndarray], np.ndarray]] = None,
        project_fn: Optional[Callable[[np.ndarray, np.ndarray],
                                      Tuple[np.ndarray, np.ndarray,
                                            np.ndarray]]] = None,
        radius_fn: Optional[Callable[[Tuple[DSOEntry, ...], np.ndarray,
                                      np.ndarray], np.ndarray]] = None,
        ) -> DSOSelection:
    """Select one deterministic visible set for both DSO drawing and picking."""
    arrays = _catalog_arrays(catalog)
    considered = len(arrays.entries)
    profile = "full" if full else "builtin"
    catalog_sha = str((catalog.meta or {}).get("data_sha256", ""))
    if cap is None:
        cap = FULL_DSO_MAX_CANDIDATES if full else considered
    cap = max(1, int(cap))
    try:
        magnitude_limit = float(limit_magnitude)
    except (TypeError, ValueError):
        magnitude_limit = 99.0
    if not np.isfinite(magnitude_limit):
        magnitude_limit = 99.0
    try:
        short_px = float(viewport_short_px)
    except (TypeError, ValueError):
        short_px = 800.0
    if not np.isfinite(short_px) or short_px <= 0.0:
        short_px = 800.0
    fov = max(1.0, min(180.0, float(fov_deg)))
    min_size = (
        fov * 60.0 / short_px * FULL_DSO_MIN_SIZE_PIXEL_FRACTION
        if full else 0.0)
    min_radius = FULL_DSO_MIN_RADIUS_PX if full else 0.0
    if considered == 0:
        return _empty_selection(
            considered, magnitude_limit, min_size, min_radius, cap,
            profile, catalog_sha)

    altaz_vectors = j2000_to_altaz_many(
        arrays.vectors, station, float(jd_ut1))
    az_deg, alt_deg = azalt_from_vec_many(altaz_vectors)
    center = vec_from_azalt(center_az_deg, center_alt_deg)
    dot = np.clip(altaz_vectors @ center, -1.0, 1.0)
    cross = np.linalg.norm(np.cross(altaz_vectors, center), axis=1)
    separation = np.degrees(np.arctan2(cross, dot))
    raw_limit = magnitude_limit + (
        FULL_DSO_MAX_EXTINCTION_DM if full else 0.0)
    indices = np.flatnonzero(
        (alt_deg >= 0.0)
        & (separation <= fov)
        & (arrays.magnitude <= raw_limit))
    effective = arrays.magnitude[indices].copy()
    apparent = alt_deg[indices].copy()
    screen_x = np.full(len(indices), np.nan, dtype=float)
    screen_y = np.full(len(indices), np.nan, dtype=float)
    radius = np.full(len(indices), np.nan, dtype=float)

    if full and len(indices):
        delta = np.fromiter(
            (extinction_delta_mag(float(alt_deg[index]), extinction_k)
             for index in indices),
            dtype=float, count=len(indices))
        effective = effective + delta
        keep = effective <= magnitude_limit
        indices = indices[keep]
        effective = effective[keep]
        apparent = apparent[keep]
        screen_x = screen_x[keep]
        screen_y = screen_y[keep]
        radius = radius[keep]

    if full and apparent_alt_fn is not None and len(indices):
        apparent = np.asarray(
            apparent_alt_fn(alt_deg[indices]), dtype=float)
        keep = np.isfinite(apparent) & (apparent >= 0.0)
        indices = indices[keep]
        effective = effective[keep]
        apparent = apparent[keep]
        screen_x = screen_x[keep]
        screen_y = screen_y[keep]
        radius = radius[keep]

    # 投影/半径回调都在**同一批候选**上跑（都在 cap 之前），最后再合并掩码：
    # 先按可见性裁掉一批再喂 radius_fn，会让回调拿到的长度和 project_fn 不一致
    # （4 个候选投出 3 个可见，radius_fn 却被要求返回 3 个），调用方无法对齐。
    visible_mask = np.ones(len(indices), dtype=bool)
    if full and project_fn is not None and len(indices):
        screen_x, screen_y, visible = project_fn(
            az_deg[indices], alt_deg[indices])
        screen_x = np.asarray(screen_x, dtype=float)
        screen_y = np.asarray(screen_y, dtype=float)
        visible_mask = (
            np.asarray(visible, dtype=bool)
            & np.isfinite(screen_x) & np.isfinite(screen_y))

    if len(indices):
        candidate_entries = tuple(arrays.entries[index] for index in indices)
        known_size = np.isfinite(arrays.size_arcmin[indices])
        if radius_fn is not None:
            radius = np.asarray(radius_fn(
                candidate_entries, az_deg[indices], alt_deg[indices]),
                dtype=float)
            size_keep = (known_size & (
                (radius >= min_radius)
                | (effective <= magnitude_limit
                   - FULL_DSO_SUBPIXEL_MAG_MARGIN)))
        else:
            size_keep = known_size & (
                arrays.size_arcmin[indices] >= min_size)
        if full:
            # 全量层：角径未知但足够亮的也画（LOD 退化为点），否则整晚一片空白。
            size_keep = size_keep | (
                ~known_size
                & (effective <= magnitude_limit
                   - FULL_DSO_UNKNOWN_SIZE_MAG_MARGIN))
        # 内置层只画有角径的条目：没有角径就无法给出可解释的大小，不猜。
        keep = visible_mask & size_keep
        indices = indices[keep]
        effective = effective[keep]
        apparent = apparent[keep]
        screen_x = screen_x[keep]
        screen_y = screen_y[keep]
        radius = radius[keep]

    matched = len(indices)
    if matched:
        order = sorted(
            range(matched),
            key=lambda position: (
                float(effective[position])
                if np.isfinite(effective[position]) else 99.0,
                -float(radius[position])
                if np.isfinite(radius[position]) else (
                    -float(arrays.size_arcmin[indices[position]])
                    if np.isfinite(arrays.size_arcmin[indices[position]])
                    else 0.0),
                arrays.entries[indices[position]].name,
            ),
        )
        chosen = order[:cap]
        indices = indices[chosen]
        effective = effective[chosen]
        apparent = apparent[chosen]
        screen_x = screen_x[chosen]
        screen_y = screen_y[chosen]
        radius = radius[chosen]
    return DSOSelection(
        entries=tuple(arrays.entries[index] for index in indices),
        az_deg=az_deg[indices].copy(),
        alt_deg=alt_deg[indices].copy(),
        apparent_alt_deg=apparent.copy(),
        screen_x=screen_x.copy(),
        screen_y=screen_y.copy(),
        radius_px=radius.copy(),
        effective_magnitude=effective.copy(),
        considered=considered,
        matched_before_cap=matched,
        omitted=max(0, matched - len(indices)),
        magnitude_limit=magnitude_limit,
        min_size_arcmin=min_size,
        min_radius_px=min_radius,
        cap=cap,
        profile=profile,
        catalog_sha=catalog_sha,
    )
