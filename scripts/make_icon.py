# -*- coding: utf-8 -*-
"""把桌面端 logo 原图（黑底金属花瓣）做成应用图标：web/public/laap-icon.png + laap-icon.ico。

    python scripts/make_icon.py [原图路径]

做法：按亮度找主体外接框 → 裁成正方形（留 3% 边）→ 圆形蒙版（4× 超采样抗锯齿）
→ 出 512 PNG 与多尺寸 ICO（16/24/32/48/64/128/256）。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "public"
DEFAULT_SRC = ROOT / "assets" / "brand" / "laap-icon-source.png"


def build(src: Path) -> None:
    im = Image.open(src).convert("RGB")
    g = im.convert("L")
    box = g.point(lambda v: 255 if v > 60 else 0).getbbox()
    if not box:
        box = (0, 0, im.width, im.height)
    l, t, r, b = box
    cx, cy = (l + r) / 2.0, (t + b) / 2.0
    side = int(max(r - l, b - t) * 1.06)  # 3% 边
    x0 = int(round(cx - side / 2))
    y0 = int(round(cy - side / 2))
    sq = im.crop((x0, y0, x0 + side, y0 + side)).resize((1024, 1024), Image.Resampling.LANCZOS)

    # 圆形蒙版（超采样后缩小 → 边缘平滑）
    ss = 4
    mask = Image.new("L", (1024 * ss, 1024 * ss), 0)
    d = ImageDraw.Draw(mask)
    pad = 10 * ss
    d.ellipse((pad, pad, 1024 * ss - pad, 1024 * ss - pad), fill=255)
    mask = mask.resize((1024, 1024), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    out.paste(sq, (0, 0), mask)

    OUT.mkdir(parents=True, exist_ok=True)
    out.resize((512, 512), Image.Resampling.LANCZOS).save(OUT / "laap-icon.png")
    out.resize((256, 256), Image.Resampling.LANCZOS).save(
        OUT / "laap-icon.ico",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
    )
    print("ok:", OUT / "laap-icon.png", OUT / "laap-icon.ico")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SRC)
