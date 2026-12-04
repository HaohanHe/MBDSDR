# SPDX-License-Identifier: MIT
"""Licensed all-sky Milky Way texture loading and J2000 sampling."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

import numpy as np

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TEXTURE_PATH = DATA_DIR / "milkyway_mellinger_2048x1024.png"
METADATA_PATH = DATA_DIR / "milkyway_mellinger.json"


class MilkyWayUnavailable(RuntimeError):
    """The licensed texture is missing, corrupt, or cannot be decoded."""


@dataclass(frozen=True)
class MilkyWayTexture:
    rgb: np.ndarray
    meta: dict

    @property
    def width(self) -> int:
        return int(self.rgb.shape[1])

    @property
    def height(self) -> int:
        return int(self.rgb.shape[0])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=2)
def load_milkyway_texture(path: Optional[str] = None) -> MilkyWayTexture:
    texture_path = Path(path) if path else TEXTURE_PATH
    try:
        meta = json.loads(METADATA_PATH.read_text(encoding="utf-8"))["meta"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise MilkyWayUnavailable("银河纹理元数据缺失或损坏") from exc
    if meta.get("projection") != "equirectangular_j2000_stellarium_v1":
        raise MilkyWayUnavailable("银河纹理投影标识不受支持")
    try:
        if _sha256(texture_path) != meta["sha256"]:
            raise MilkyWayUnavailable("银河纹理 SHA-256 与元数据不一致")
        from PIL import Image
        with Image.open(texture_path) as image:
            rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
        expected = (int(meta["height"]), int(meta["width"]), 3)
    except MilkyWayUnavailable:
        raise
    except (OSError, ImportError, ValueError, KeyError, TypeError) as exc:
        raise MilkyWayUnavailable("银河纹理无法解码") from exc
    if rgb.shape != expected or not np.isfinite(rgb).all():
        raise MilkyWayUnavailable(
            f"银河纹理尺寸/像素非法: {rgb.shape} != {expected}")
    return MilkyWayTexture(rgb=rgb, meta=meta)


def brightness_factor(sky_brightness: float) -> float:
    """Continuous daylight suppression; 0=night, 1=day."""
    value = float(sky_brightness)
    if not np.isfinite(value):
        return 0.0
    value = float(np.clip(value, 0.0, 1.0))
    return 0.65 * (1.0 - value) ** 2


def sample_milkyway(texture: MilkyWayTexture, ra_deg, dec_deg) -> np.ndarray:
    """Bilinearly sample the Stellarium-oriented J2000 equirectangular texture."""
    ra = np.asarray(ra_deg, dtype=np.float32)
    dec = np.asarray(dec_deg, dtype=np.float32)
    u = np.mod(0.25 - ra / 360.0, 1.0)
    v = np.clip(0.5 - dec / 180.0, 0.0, 1.0)
    x = u * texture.width - 0.5
    y = v * texture.height - 0.5
    x0 = np.floor(x).astype(np.int64)
    y0_raw = np.floor(y).astype(np.int64)
    y1_raw = y0_raw + 1
    fx = x - x0
    fy = y - y0_raw
    x1 = (x0 + 1) % texture.width
    y0 = np.clip(y0_raw, 0, texture.height - 1)
    y1 = np.clip(y1_raw, 0, texture.height - 1)
    top = (texture.rgb[y0, x0] * (1.0 - fx[..., None])
           + texture.rgb[y0, x1] * fx[..., None])
    bottom = (texture.rgb[y1, x0] * (1.0 - fx[..., None])
              + texture.rgb[y1, x1] * fx[..., None])
    return top * (1.0 - fy[..., None]) + bottom * fy[..., None]
