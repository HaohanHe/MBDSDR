#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# -*- coding: utf-8 -*-
"""
MBDSDR 应用图标生成脚本（与空间端 / VibeLab 统一几何 logo）
==========================================================
一条轨道环（右侧开口）+ 黄铜四角星 + 三道射电波 + 卫星点 + 小星。
只用圆 / 弧 / 四角星三种简单几何形；深空底 #070B14 → #1E2A3C 径向渐变。

输出（与本脚本同目录 assets/）：
  icon.png      256x256 主图标（圆角透明底）
  icon_48.png   48x48
  icon_16.png   16x16
  icon.ico      Windows 多尺寸（16/32/48/256）
  icon.icns     macOS（不透明方形，系统自动圆角遮罩）

用法:
  python3 generate_icon.py
"""

import math
import os
from PIL import Image, ImageDraw

CREAM = (243, 233, 214, 255)
BRASS_L = (236, 196, 136, 255)
BRASS_D = (176, 120, 62, 255)
BRASS_DOT = (216, 162, 94, 255)
WAVE1 = (156, 214, 240, 255)
WAVE2 = (110, 170, 214, 255)
WAVE3 = (76, 128, 176, 255)

S = 1024


def _draw_logo(img, scale, cx=418, cy=512, ring_r=252, ring_w=30):
    """在已铺好背景的 RGBA 画布上按 1024 坐标画 logo。"""
    W = S * scale
    P = lambda v: v * scale
    d = ImageDraw.Draw(img)

    def arc_with_caps(c, r, a0, a1, width, color):
        rc = r - width / 2.0
        bbox = [P(c[0] - rc), P(c[1] - rc), P(c[0] + rc), P(c[1] + rc)]
        d.arc(bbox, a0, a1, fill=color, width=P(width))
        for ang in (a0, a1):
            ex = c[0] + rc * math.cos(math.radians(ang))
            ey = c[1] + rc * math.sin(math.radians(ang))
            d.ellipse([P(ex - width / 2), P(ey - width / 2), P(ex + width / 2), P(ey + width / 2)], fill=color)

    arc_with_caps((cx, cy), ring_r, 34, 326, ring_w, CREAM)

    a = 207
    rc_ring = ring_r - ring_w / 2
    dx = cx + rc_ring * math.cos(math.radians(a))
    dy = cy + rc_ring * math.sin(math.radians(a))
    d.ellipse([P(dx - 22), P(dy - 22), P(dx + 22), P(dy + 22)], fill=BRASS_DOT)

    def star4(scx, scy, rv, rh, ri):
        pts = []
        for k in range(8):
            ang = math.radians(-90 + k * 45)
            r = (rv if k in (0, 4) else rh) if k % 2 == 0 else ri
            pts.append((P(scx + r * math.cos(ang)), P(scy + r * math.sin(ang))))
        return pts

    # 四角星（简单的两段渐变：半高处分界，避免逐像素开销）
    scx, scy = cx - 14, cy - 8
    top = star4(scx, scy, 150, 112, 34)
    d.polygon(top, fill=BRASS_L)
    mid = [p for p in top if p[1] >= P(scy)]
    if len(mid) >= 3:
        d.polygon(mid, fill=BRASS_D)

    d.polygon(star4(cx + 74, cy - 112, 34, 26, 8), fill=(243, 233, 214, 235))
    for r, col, sp in ((322, WAVE1, 26), (386, WAVE2, 21), (448, WAVE3, 16)):
        arc_with_caps((cx, cy), r, -sp, sp, 26, col)


def render_master(scale=2):
    W = S * scale
    bg = Image.new("RGB", (W, W), (7, 11, 20))
    px = bg.load()
    cx_bg, cy_bg = W * 0.5, W * 0.46
    maxr = math.hypot(W * 0.5, W * 0.5)
    for y in range(W):
        for x in range(W):
            r = math.hypot(x - cx_bg, y - cy_bg) / maxr
            t = max(0.0, 1.0 - r) ** 2 * 0.9
            px[x, y] = (int(7 + t * 22), int(11 + t * 26), int(20 + t * 38))
    img = bg.convert("RGBA")
    _draw_logo(img, scale)
    return img.resize((S, S), Image.LANCZOS)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    master = render_master(2)
    rounded = master.copy()
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.11), fill=255)
    rounded.putalpha(mask)

    for name, sz in (("icon.png", 256), ("icon_48.png", 48), ("icon_16.png", 16)):
        path = os.path.join(here, name)
        rounded.resize((sz, sz), Image.LANCZOS).save(path, format="PNG")
        print(f"[ok] {path}  {sz}x{sz}")

    ico_path = os.path.join(here, "icon.ico")
    rounded.resize((256, 256), Image.LANCZOS).save(
        ico_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (256, 256)]
    )
    print(f"[ok] {ico_path}  ICO(16/32/48/256)")

    icns_path = os.path.join(here, "icon.icns")
    master.convert("RGB").save(
        icns_path, format="ICNS",
        sizes=[(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)],
    )
    print(f"[ok] {icns_path}  ICNS")


if __name__ == "__main__":
    main()
