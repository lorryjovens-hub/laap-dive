# -*- coding: utf-8 -*-
"""实时视频帧泵 —— 把屏幕帧喂进豆包 Seed-Realtime（1.3.0.0「端到端实时音视频通话」）的会话。

协议对照（跟开源 OpenSkydive 的 src/agent/doubao.js 同一套，2026-12-20 实测）：
    session.create :  extension: {"video": {"frame_format": "JPEG", "frame_rate": 2}}
    一帧            :  {"type": "input_image_buffer.append", "image": "<base64 JPEG>"}
    限速            :  ≤ 2 帧/秒（间隔 ≥ 500ms；更快的帧网关会静默丢弃）
    只发变了的帧     :  画面没变就不发（不发 = 不花钱；豆包按视觉分钟计费）

所以这里做三件事：
  1) 抓一张屏（优先活动窗口，裁不到就整屏）→ 缩到 ≤ max_width → JPEG
  2) 16x12 灰度指纹比较：跟上一帧差得不够多就不发
  3) 按 fps 限速往上游发
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import time
from typing import Any, Optional

# 默认值（设置页的 voice.video 可改）
DEFAULTS = {"fps": 2, "max_width": 1024, "quality": 70, "threshold": 5.0}


def _block_file():
    try:
        import laap_dive_paths as P  # noqa: PLC0415
        d = P.state_dir()
    except Exception:  # noqa: BLE001
        from pathlib import Path  # noqa: PLC0415
        d = Path.home() / ".laap" / "dive"
    return d / "dive-rt-block.json"


def rt_block(seconds: Optional[float] = None, why: str = "") -> tuple[float, str]:
    """Seed-Realtime 被 403 挡回去的记录（跨进程共享）：写入 / 读出 (until, why)。"""
    p = _block_file()
    if seconds is None:
        try:
            d = json.loads(p.read_text("utf-8"))
            return float(d.get("until") or 0.0), str(d.get("why") or "")
        except Exception:  # noqa: BLE001
            return 0.0, ""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"until": time.time() + float(seconds), "why": why}, ensure_ascii=False), "utf-8")
    except Exception:  # noqa: BLE001
        pass
    return time.time() + float(seconds), why


def cfg() -> dict:
    """从设置读视频参数，夹到安全范围（fps 1–2、宽 320–1920、质量 40–90）。"""
    v = dict(DEFAULTS)
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        vv = ((S.load().get("voice") or {}).get("video") or {})
        if isinstance(vv, dict):
            v.update({k: vv.get(k, v[k]) for k in v})
    except Exception:  # noqa: BLE001
        pass
    try:
        v["fps"] = max(1, min(2, int(float(v.get("fps") or 2))))
        v["max_width"] = max(320, min(1920, int(float(v.get("max_width") or 1024))))
        v["quality"] = max(40, min(90, int(float(v.get("quality") or 70))))
        v["threshold"] = max(0.0, min(60.0, float(v.get("threshold", 5.0))))
    except Exception:  # noqa: BLE001
        v = dict(DEFAULTS)
    v["min_gap"] = 1.0 / float(v["fps"])
    return v


def realtime_enabled() -> bool:
    """voice.realtime_video（默认开）。开了才走 Seed-Realtime 带眼睛；关了/没开通就纯语音 Seeduplex。"""
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return bool((S.load().get("voice") or {}).get("realtime_video", True))
    except Exception:  # noqa: BLE001
        return True


# ─────────────────────────── 帧处理（纯函数，好测） ───────────────────────────

def sig_of(img) -> bytes:
    """16x12 灰度指纹（比较用，不看颜色）。"""
    small = img.convert("L").resize((16, 12))
    return small.tobytes()


def diff_of(a: Optional[bytes], b: Optional[bytes]) -> float:
    """两帧指纹的平均绝对差（0–255）。缺一个 → 当作最大。"""
    if not a or not b or len(a) != len(b):
        return 255.0
    if a == b:
        return 0.0
    return sum(abs(x - y) for x, y in zip(a, b)) / float(len(a))


def encode_jpeg(img, max_width: int = 1024, quality: int = 70) -> tuple[bytes, int, int]:
    """缩到 ≤max_width（不放大）→ JPEG 字节 + 最终宽高。"""
    w, h = img.size
    if w > max_width and w > 0:
        nh = max(1, int(round(h * max_width / float(w))))
        img = img.resize((max_width, nh))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img.size[0], img.size[1]


# ─────────────────────────── 抓屏 ───────────────────────────

def active_window_rect() -> Optional[tuple[int, int, int, int]]:
    """前台窗口的屏幕矩形 (l, t, r, b)；拿不到或太小 → None（外层退回整屏）。"""
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return None
        rc = wintypes.RECT()
        if not u32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
        l, t, r, b = rc.left, rc.top, rc.right, rc.bottom
        if r - l < 200 or b - t < 150:
            return None
        # 裁到主屏范围内（负坐标 / 超出会被 ImageGrab 拒）
        sw, sh = u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)
        l, t = max(0, l), max(0, t)
        r, b = min(sw, r), min(sh, b)
        if r - l < 200 or b - t < 150:
            return None
        return (l, t, r, b)
    except Exception:  # noqa: BLE001
        return None


def grab(bbox: Optional[tuple[int, int, int, int]] = None):
    """抓屏（PIL ImageGrab，Windows 可用；失败返回 (None, err)）。"""
    try:
        from PIL import ImageGrab  # noqa: PLC0415
        return ImageGrab.grab(bbox=bbox) if bbox else ImageGrab.grab(), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def capture_frame(max_width: int = 1024, quality: int = 70, whole_screen: bool = False) -> dict:
    """抓一帧并编好。返回 {ok, jpeg, sig, w, h, source, err}。"""
    bbox = None if whole_screen else active_window_rect()
    img, err = grab(bbox)
    if img is None and bbox is not None:
        img, err = grab(None)
        bbox = None
    if img is None:
        return {"ok": False, "err": err or "grab failed"}
    jpeg, w, h = encode_jpeg(img, max_width=max_width, quality=quality)
    return {"ok": True, "jpeg": jpeg, "sig": sig_of(img), "w": w, "h": h,
            "source": "window" if bbox else "screen"}


# ─────────────────────────── 泵 ───────────────────────────

class FramePump:
    """一条会话一个泵：抓帧 → 变了才发 → ≤fps。"""

    def __init__(self, send_json, cid: str = "", whole_screen: bool = False) -> None:
        self.send_json = send_json          # async fn(dict) -> None（往上游 ws 发 JSON）
        self.cid = cid
        self.whole_screen = whole_screen
        self.stop = asyncio.Event()
        self.stats: dict = {"sent": 0, "skipped_same": 0, "fail": 0, "last_ts": 0.0, "last_sig": None,
                            "w": 0, "h": 0, "source": ""}
        self._last_sent_at = 0.0
        self._sig: Optional[bytes] = None

    def should_send(self, now: float, sig: bytes, min_gap: float, threshold: float) -> bool:
        if now - self._last_sent_at < min_gap:
            return False
        if diff_of(sig, self._sig) < threshold:
            return False
        return True

    async def run(self, cfg_override: Optional[dict] = None) -> None:
        c = dict(cfg_override or cfg())
        while not self.stop.is_set():
            try:
                await asyncio.sleep(0.04)
                now = time.monotonic()
                if now - self._last_sent_at < c["min_gap"]:
                    continue
                fr = await asyncio.to_thread(capture_frame, c["max_width"], c["quality"], self.whole_screen)
                if not fr.get("ok"):
                    self.stats["fail"] += 1
                    await asyncio.sleep(0.5)
                    continue
                if not self.should_send(now, fr["sig"], c["min_gap"], c["threshold"]):
                    self.stats["skipped_same"] += 1
                    continue
                await self.send_json({"type": "input_image_buffer.append",
                                      "image": base64.b64encode(fr["jpeg"]).decode("ascii")})
                self._last_sent_at = now
                self._sig = fr["sig"]
                self.stats.update({"sent": self.stats["sent"] + 1, "last_ts": time.time(),
                                   "w": fr["w"], "h": fr["h"], "source": fr["source"]})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.stats["fail"] += 1
                self.stats["last_err"] = f"{type(exc).__name__}: {exc}"
                await asyncio.sleep(0.5)
