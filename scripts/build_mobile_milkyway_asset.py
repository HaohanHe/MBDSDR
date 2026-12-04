#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build the mobile Milky Way point cloud from the licensed desktop texture."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
TEXTURE = ROOT / "mbdsdr_ai/data/milkyway_mellinger_2048x1024.png"
META = ROOT / "mbdsdr_ai/data/milkyway_mellinger.json"
OUTPUT = ROOT / "mobile/assets/sky/milkyway.json"
GRID_DEG = 1.0
MAX_POINTS = 6000
LUMA_THRESHOLD = 0.015


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    meta = json.loads(META.read_text(encoding="utf-8"))["meta"]
    if meta.get("projection") != "equirectangular_j2000_stellarium_v1":
        raise SystemExit("unsupported Milky Way projection")
    if _sha256(TEXTURE) != meta["sha256"]:
        raise SystemExit("Milky Way texture SHA-256 mismatch")

    with Image.open(TEXTURE) as image:
        rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    height, width = rgb.shape[:2]
    if (width, height) != (int(meta["width"]), int(meta["height"])):
        raise SystemExit("Milky Way texture dimensions mismatch")

    ra = np.arange(0.0, 360.0, GRID_DEG, dtype=np.float32)
    dec = np.arange(-89.5, 90.0, GRID_DEG, dtype=np.float32)
    ra_grid, dec_grid = np.meshgrid(ra, dec)
    u = np.mod(0.25 - ra_grid / 360.0, 1.0)
    v = np.clip(0.5 - dec_grid / 180.0, 0.0, 1.0)
    x = np.floor(u * width).astype(np.int64) % width
    y = np.floor(v * height).astype(np.int64).clip(0, height - 1)
    samples = rgb[y, x]
    luma = (samples[..., 0] * 0.2126
            + samples[..., 1] * 0.7152
            + samples[..., 2] * 0.0722)
    candidates = np.argwhere(luma > LUMA_THRESHOLD)
    if candidates.size == 0:
        raise SystemExit("Milky Way texture has no samples above threshold")
    scores = luma[candidates[:, 0], candidates[:, 1]]
    order = np.argsort(-scores, kind="stable")[:MAX_POINTS]
    chosen = candidates[order]
    chosen_scores = scores[order]
    intensity = np.clip(
        (chosen_scores - LUMA_THRESHOLD) / (0.35 - LUMA_THRESHOLD),
        0.0,
        1.0,
    ) ** 0.65

    points: list[list[float]] = []
    for (row, col), strength in zip(chosen, intensity):
        points.append([
            round(float(ra_grid[row, col]), 4),
            round(float(dec_grid[row, col]), 4),
            round(float(strength), 4),
        ])
    points.sort(key=lambda point: (point[0], point[1]))

    payload = {
        "meta": {
            "schema": "mbdsdr.mobile_milkyway_points.v1",
            "source": meta["source"],
            "source_name": meta["source_name"],
            "source_url": meta["source_url"],
            "source_license": meta["source_license"],
            "attribution": meta["attribution"],
            "source_sha256": meta["sha256"],
            "coordinate_frame": "J2000 equatorial",
            "sampling": {
                "grid_deg": GRID_DEG,
                "max_points": MAX_POINTS,
                "luma_threshold": LUMA_THRESHOLD,
                "method": "stable top-luminance equirectangular cell centers",
            },
        },
        "points": points,
    }
    OUTPUT.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"wrote {len(points)} points to {OUTPUT}")


if __name__ == "__main__":
    main()
