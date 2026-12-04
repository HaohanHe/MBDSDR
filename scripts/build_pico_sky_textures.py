#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build PICO day/night sky textures from the licensed Milky Way point cloud.

The imported PICO textures contained an undocumented low-frequency grey band.
This script removes that smooth background deterministically while preserving
high-frequency stars, lines and labels, then derives four night variants by
adding the same 6000-point Mellinger asset used by the mobile app.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SKY_DIR = ROOT / "spatial/app/src/main/assets/sky"
POINTS = ROOT / "mobile/assets/sky/milkyway.json"
SOURCE_TEXTURE = ROOT / "mbdsdr_ai/data/milkyway_mellinger_2048x1024.png"
PROVENANCE = SKY_DIR / "milkyway_provenance.json"
VARIANTS = ("stars", "stars_lines", "stars_labels", "stars_both")
WIDTH, HEIGHT = 2048, 1024
CLEAN_RADIUS = 9
POINT_RADIUS = 3
POINT_BLUR = 1.2
# Embedded recovery anchors: regeneration remains safe if provenance is deleted or
# a run is interrupted after writing only some day textures.
ORIGINAL_IMPORTED_SHA256 = {
    "stars": "4392892c341eb7a4346b46e020ad44cca2254cd5d7fadb9b629435916ac2997b",
    "stars_lines": "e16312b25c67c6dbf9da733b3f1455dd240c577367e488009a8e8fcb8de0569d",
    "stars_labels": "dedc7b8ec35cd94fd74c1493624f01925de25c7db92aeaa452582ae2a2fa3913",
    "stars_both": "b94c42c1a1c359b5588c2f3b6c174efcba52865a6b520eb1e5235dd8e967bd1a",
}
CLEANED_DAY_SHA256 = {
    "stars": "848236850db4f3eee1572adcd53a82096d1dc7445ceba0a7daa66fb3ca974906",
    "stars_lines": "0c1371689f719e095c6dbf0c3268c93d8ef39e0af20489b5a2b2f5bf60b13c7d",
    "stars_labels": "100e37c8b7b332c0bc695bed2e170fb399f166c4609f47cc3cfcf8a077d6c327",
    "stars_both": "56ed8a2e71430f2bd5248d3664af33d1aa7e32c21014d145ecfb8c564afff0bf",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_points() -> list[list[float]]:
    payload = json.loads(POINTS.read_text(encoding="utf-8"))
    meta = payload.get("meta", {})
    if meta.get("schema") != "mbdsdr.mobile_milkyway_points.v1":
        raise SystemExit("unsupported mobile Milky Way schema")
    if meta.get("source_sha256") != _sha256(SOURCE_TEXTURE):
        raise SystemExit("licensed source texture SHA-256 mismatch")
    points = payload.get("points")
    if not isinstance(points, list) or not 1 <= len(points) <= 10000:
        raise SystemExit("Milky Way points must be a non-empty bounded array")
    for point in points:
        if not isinstance(point, list) or len(point) != 3:
            raise SystemExit("invalid Milky Way point shape")
        ra, dec, intensity = map(float, point)
        if not all(np.isfinite([ra, dec, intensity])):
            raise SystemExit("non-finite Milky Way point")
        if not (0 <= ra < 360 and -90 <= dec <= 90 and 0 <= intensity <= 1):
            raise SystemExit("Milky Way point out of range")
    return points


def _clean_imported_texture(image: Image.Image) -> Image.Image:
    if image.size != (WIDTH, HEIGHT):
        image = image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    smooth = np.asarray(
        image.convert("RGB").filter(ImageFilter.GaussianBlur(CLEAN_RADIUS)),
        dtype=np.float32,
    )
    background_level = float(np.median(smooth))
    cleaned = np.clip(rgb - smooth + background_level, 0, 255).astype(np.uint8)
    return Image.fromarray(cleaned, mode="RGB")


def _milkyway_layer(points: list[list[float]]) -> Image.Image:
    # PICO's imported sky sphere uses u=ra/360 (verified against named HYG
    # stars), unlike the Mellinger source panorama's u=(0.25-ra/360) mod 1.
    layer = Image.new("L", (WIDTH, HEIGHT), 0)
    draw = ImageDraw.Draw(layer)
    for ra, dec, intensity in points:
        u = (ra / 360.0) % 1.0
        v = min(1.0, max(0.0, 0.5 - dec / 180.0))
        x = int(u * WIDTH) % WIDTH
        y = min(HEIGHT - 1, int(v * HEIGHT))
        value = int(round(255 * (0.12 + 0.88 * intensity)))
        radius = POINT_RADIUS
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=value)
        if x < radius:
            draw.ellipse(
                (x - radius + WIDTH, y - radius, x + radius + WIDTH, y + radius),
                fill=value,
            )
        elif x >= WIDTH - radius:
            draw.ellipse(
                (x - radius - WIDTH, y - radius, x + radius - WIDTH, y + radius),
                fill=value,
            )
    layer = layer.filter(ImageFilter.GaussianBlur(POINT_BLUR))
    return Image.merge(
        "RGB",
        (
            layer.point(lambda value: int(value * 0.72)),
            layer.point(lambda value: int(value * 0.78)),
            layer,
        ),
    )


def _write_atomic(path: Path, image: Image.Image) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    image.save(temporary, format="PNG", optimize=True)
    temporary.replace(path)


def main() -> None:
    points = _load_points()
    previous_meta = {}
    if PROVENANCE.exists():
        previous_payload = json.loads(PROVENANCE.read_text(encoding="utf-8"))
        previous_meta = previous_payload.get("meta", {})
        if previous_meta.get("schema") != "mbdsdr.pico_sky_textures.v1":
            raise SystemExit("unsupported PICO sky provenance schema")

    milkyway = _milkyway_layer(points)
    day_hashes: dict[str, str] = {}
    night_hashes: dict[str, str] = {}
    imported_hashes: dict[str, str] = {}
    original_hashes = previous_meta.get("original_imported_sha256", ORIGINAL_IMPORTED_SHA256)
    cleaned_hashes = previous_meta.get("day_output_sha256", CLEANED_DAY_SHA256)
    for variant in VARIANTS:
        path = SKY_DIR / f"{variant}.png"
        current_hash = _sha256(path)
        imported_hashes[variant] = current_hash
        recorded_day = cleaned_hashes.get(variant)
        if current_hash == original_hashes.get(variant):
            day = _clean_imported_texture(Image.open(path))
        elif current_hash == recorded_day:
            day = Image.open(path).convert("RGB")
        else:
            raise SystemExit(f"{path.name} changed outside the deterministic builder")
        if day.size != (WIDTH, HEIGHT):
            raise SystemExit(f"{path.name} dimensions mismatch")
        night = Image.fromarray(
            np.clip(
                np.asarray(day, dtype=np.uint16)
                + np.asarray(milkyway, dtype=np.uint16),
                0,
                255,
            ).astype(np.uint8),
            mode="RGB",
        )
        _write_atomic(path, day)
        night_path = SKY_DIR / f"{variant}_milkyway.png"
        _write_atomic(night_path, night)
        day_hashes[variant] = _sha256(path)
        night_hashes[variant] = _sha256(night_path)

    payload = {
        "meta": {
            "schema": "mbdsdr.pico_sky_textures.v1",
            "source": "Axel Mellinger",
            "source_name": "Fullsky Milky Way panorama",
            "source_sha256": _sha256(SOURCE_TEXTURE),
            "source_license": "Permission to modify and redistribute with proper credit",
            "attribution": (
                "Fullsky Milky Way panorama by Axel Mellinger, University of Potsdam, "
                "Germany; distributed via Stellarium. Used with permission under the "
                "credit-required redistribution terms recorded in Stellarium CREDITS §4.4."
            ),
            "point_asset": "mobile/assets/sky/milkyway.json",
            "point_asset_sha256": _sha256(POINTS),
            "point_count": len(points),
            "mapping": "PICO sky sphere: u=ra_deg/360; v_top=0.5-dec_deg/180",
            "day_cleanup": (
                "Subtract a 9px Gaussian-smoothed background and restore its median; "
                "removes the imported undocumented low-frequency band while retaining "
                "high-frequency stars, lines and labels."
            ),
            "night_composite": (
                "Add a deterministic 3px-radius, 1.2px-blurred point layer derived only "
                "from the licensed 6000-point Mellinger asset. Display intensity is not "
                "an observed sky-brightness measurement."
            ),
            "original_imported_sha256": original_hashes or imported_hashes,
            "day_output_sha256": day_hashes,
            "night_output_sha256": night_hashes,
        }
    }
    PROVENANCE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(VARIANTS)} day and {len(VARIANTS)} night textures to {SKY_DIR}")


if __name__ == "__main__":
    main()
