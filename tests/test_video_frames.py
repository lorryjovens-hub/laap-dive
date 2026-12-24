#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""laap_dive_video 契约：帧编码 / 灰度指纹去重 / 限速（≤2fps）/ 设置夹紧。离线、不抓屏。"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import laap_dive_video as V  # noqa: E402
from PIL import Image  # noqa: E402


def _img(color=(20, 30, 40), size=(1600, 900)) -> Image.Image:
    return Image.new("RGB", size, color)


def main() -> int:
    # 1) 设置夹紧：fps 只能 1–2，宽 320–1920，质量 40–90
    c = V.cfg()
    assert 1 <= c["fps"] <= 2 and 320 <= c["max_width"] <= 1920 and 40 <= c["quality"] <= 90, c
    assert abs(c["min_gap"] - 1.0 / c["fps"]) < 1e-6

    # 2) JPEG 编码 + 缩放（1600→不超过 1024，且不放大小的图）
    jpeg, w, h = V.encode_jpeg(_img(), max_width=1024, quality=70)
    assert jpeg[:3] == b"\xff\xd8\xff" and w == 1024 and h == 576, (len(jpeg), w, h)
    small = _img(size=(400, 300))
    j2, w2, h2 = V.encode_jpeg(small, max_width=1024, quality=70)
    assert (w2, h2) == (400, 300), (w2, h2)
    assert base64.b64encode(jpeg)[:8]  # 可 base64

    # 3) 灰度指纹：同图差 0；异图差大
    a, b = _img((0, 0, 0)), _img((255, 255, 255))
    sa, sb = V.sig_of(a), V.sig_of(b)
    assert len(sa) == 16 * 12
    assert V.diff_of(sa, sa) == 0.0
    assert V.diff_of(sa, sb) > 10.0
    assert V.diff_of(sa, None) == 255.0

    # 4) 限速 + 去重：首帧发；太近不发；同画面不发；不同画面且够间隔 → 发
    pump = V.FramePump(send_json=None, cid="t")
    gap = 0.5
    assert pump.should_send(10.0, sa, gap, 5.0) is True
    pump._last_sent_at, pump._sig = 10.0, sa
    assert pump.should_send(10.2, sb, gap, 5.0) is False      # 间隔不够
    assert pump.should_send(10.6, sa, gap, 5.0) is False      # 画面没变
    assert pump.should_send(10.6, sb, gap, 5.0) is True       # 变了 + 够间隔
    pump._last_sent_at, pump._sig = 10.6, sb
    assert pump.should_send(11.2, sa, gap, 5.0) is True

    # 5) 抓帧接口存在；本机（无桌面会话）可能失败 → 只要求不抛异常、结构对
    fr = V.capture_frame(max_width=640, quality=60)
    assert set(fr) >= {"ok"}, fr
    if fr.get("ok"):
        assert fr["w"] <= 640 and len(fr["jpeg"]) > 500 and len(fr["sig"]) == 192

    print("PASS laap_dive_video（夹紧 / JPEG 缩放 / 指纹去重 / ≤2fps 限速 / capture 结构）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
