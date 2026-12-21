# -*- coding: utf-8 -*-
"""LAAP-dive 的屏幕 token 编译器：把「眼前这一屏」压成几十到几百个 token 的文本。

为什么不是直接看图：
  多模态看图一次 2 秒、贵、而且模型每次都要从像素重新认一遍；
  可屏幕 95% 的时间没变（同一个窗口、同一块内容）。把「这一屏是什么」编译成一行行文本，
  快脑和打字脑就能用几十个 token 接上——「现在显示的是什么」不再是每次都问模型。

三层，能便宜就便宜：
  ① 变化层（永远便宜）：截帧 → 1280 缩图 → dHash 指纹。跟上一帧比：没变就复用上次的 token。
  ② 结构层（有 UIA 就用）：xiaozhi 桥 win_snapshot → 把控件文本压成「要素」行（去空行/限长）。
  ③ 语义层（按需 deep=True）：多模态看一眼 → 一句话（界面的意思、在做的事、可疑点），
     按帧指纹缓存——同一屏不重复问。

对外：
  compile_tokens(deep=False) → dict{ts, hash, changed, app, size, tokens, summary, frame, elements}
  last_tokens() → 上一次编译结果（给文字脑的上下文用）
  annotate(deep=False) → 给当前屏画标注（编号区 A1..C3 + 顶栏 + 语义落款），返回图片路径
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import laap_dive_settings as S

HERE = Path(__file__).resolve().parent
SHOT_DIR = Path(os.environ.get("LAAP_DIVE_SHOT_DIR") or (HERE / "_state" / "dive-shots"))
STATE_DIR = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
CACHE = STATE_DIR / "dive-screentok.json"
MAX_W = 1280

_LOCK = threading.Lock()
_LAST: Dict[str, Any] = {}


# ─────────────────────────── 抓屏 ───────────────────────────
def _foreground() -> tuple[str, tuple[int, int, int, int] | None]:
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        n = u32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(hwnd, buf, n + 1)
        r = ctypes.wintypes.RECT() if hasattr(ctypes, "wintypes") else None
        rect = None
        try:
            import ctypes.wintypes as wt
            rc = wt.RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(rc)):
                rect = (int(rc.left), int(rc.top), int(rc.width), int(rc.height))
        except Exception:  # noqa: BLE001
            rect = None
        return (buf.value or "", rect)
    except Exception:  # noqa: BLE001
        return ("", None)


def grab():
    from PIL import ImageGrab  # noqa: PLC0415
    return ImageGrab.grab()


def _shrink(img, max_w: int = MAX_W):
    w, h = img.size
    if w <= max_w:
        return img
    return img.resize((max_w, max(1, int(h * max_w / w))))


def _dhash(img) -> str:
    """16x16 灰度指纹（256 位 → 8 字节 hex）。同一屏基本不变，改一个字会变。"""
    g = img.convert("L").resize((16, 16))
    px = list(g.getdata())
    bits = 0
    for i, v in enumerate(px):
        left = px[i - 1] if i % 16 else 0
        if v > left:
            bits |= 1 << (i % 256)
    return hashlib.blake2b(str(bits).encode(), digest_size=8).hexdigest()


# ─────────────────────────── 结构层：UIA（经桥，可不可靠由桥说了算） ───────────────────────────
_BRIDGE_COOL: Dict[str, float] = {"until": 0.0}  # 桥不可用/用户在用时，60 秒内不再去问（不然每拍都要等超时）


def _uia_lines() -> List[str]:
    if not S.enabled("vision"):
        return []
    if time.time() < float(_BRIDGE_COOL.get("until") or 0):
        return []
    try:
        import laap_dive_tools as DT  # noqa: PLC0415
        txt = DT._bridge("win_snapshot", {"mode": "fast"}, timeout=2.0, retry_user_control=False)  # noqa: SLF001
    except Exception:  # noqa: BLE001
        txt = ""
    if not txt or "USER_CONTROL" in txt or "不可达" in txt or txt.startswith("❌"):
        _BRIDGE_COOL["until"] = time.time() + 60.0
        return []
    lines: List[str] = []
    for ln in str(txt).splitlines():
        s = " ".join(ln.split())
        if len(s) < 2:
            continue
        if s.startswith("──"):  # 桥的记忆注入段不要
            break
        lines.append(s[:96])
        if len(lines) >= 18:
            break
    return lines


# ─────────────────────────── 语义层：多模态看一眼 ───────────────────────────
def _caption(jpeg: bytes) -> str:
    try:
        import laap_dive_vision as V  # noqa: PLC0415
        q = ("把这一屏压成一句「屏幕 token」：不超过 55 个字，格式：界面=…，他在做=…，值得注意=…。"
             "看不清或没异常就写 无。不要 markdown。")
        t = V._ask_vision(jpeg, q, timeout=40)  # noqa: SLF001
        return " ".join(str(t or "").split())[:160]
    except Exception as exc:  # noqa: BLE001
        return f"(语义层不可用：{type(exc).__name__})"


# ─────────────────────────── 主入口 ───────────────────────────
def _load_cache() -> Dict[str, Any]:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_cache(d: Dict[str, Any]) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, CACHE)
    except Exception:  # noqa: BLE001
        pass


def compile_tokens(deep: bool = False, force: bool = False) -> Dict[str, Any]:
    """截一帧 → 编成 tokens。没变（同一指纹）且不 deep 就复用缓存的文本。"""
    t0 = time.time()
    try:
        img = grab()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"截屏失败 {type(exc).__name__}: {exc}", "tokens": ""}
    small = _shrink(img)
    h = _dhash(small)
    app, rect = _foreground()
    now = time.time()
    cache = _load_cache()
    same = (not force) and cache.get("hash") == h and cache.get("app") == app

    caption = str(cache.get("summary") or "") if same else ""
    if deep and (not caption or not same):
        import io
        buf = io.BytesIO()
        small.convert("RGB").save(buf, format="JPEG", quality=72)
        caption = _caption(buf.getvalue())

    if same and not deep and cache.get("tokens"):
        out = dict(cache)
        out.update({"unchanged": True, "ms": int((time.time() - t0) * 1000)})
        _remember(out)
        return out

    elements = _uia_lines()
    ts = time.strftime("%H:%M:%S")
    size = f"{img.size[0]}x{img.size[1]}"
    lines = [f"[屏幕token v1] {ts} app={app or '?'} 屏={size} 指纹={h}" + (f" 区={rect}" if rect else "")]
    if elements:
        lines.append("要素(" + str(len(elements)) + "): " + " ｜ ".join(elements[:12]))
    else:
        lines.append("要素: (UIA 暂不可用——此刻只有窗口标题与画面层面的语义)")
    if caption:
        lines.append("看: " + caption)
    tokens = "\n".join(lines)

    frame_path = ""
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        fp = SHOT_DIR / f"tokens-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
        small.convert("RGB").save(fp, quality=70)
        frame_path = str(fp)
    except Exception:  # noqa: BLE001
        pass

    out = {"ok": True, "ts": now, "time": ts, "date": time.strftime("%Y-%m-%d"), "app": app, "rect": rect,
           "size": size, "hash": h, "changed": not same, "tokens": tokens, "summary": caption,
           "elements": elements[:12], "frame": frame_path, "deep": bool(deep), "unchanged": False,
           "ms": int((time.time() - t0) * 1000)}
    _save_cache(out)
    _remember(out)
    return out


def _remember(out: Dict[str, Any]) -> None:
    with _LOCK:
        _LAST.clear()
        _LAST.update(out)


def last_tokens() -> Optional[Dict[str, Any]]:
    with _LOCK:
        if _LAST:
            return dict(_LAST)
    c = _load_cache()
    return c or None


def annotate(deep: bool = False) -> str:
    """给当前屏画上标注（九宫区编号 + 顶栏 + 语义落款），存图并返回路径。"""
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return f"标注要 PIL（{type(exc).__name__}）"
    info = compile_tokens(deep=deep)
    if not info.get("ok"):
        return str(info.get("error") or "截屏失败")
    try:
        img = grab().convert("RGB")
    except Exception as exc:  # noqa: BLE001
        return f"截屏失败 {type(exc).__name__}: {exc}"
    W, H = img.size
    dr = ImageDraw.Draw(img, "RGBA")

    def _font(sz: int):
        for name in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arial.ttf"):
            try:
                return ImageFont.truetype(name, sz)
            except Exception:  # noqa: BLE001
                continue
        return ImageFont.load_default()

    f = _font(max(16, W // 90))
    # 九宫区
    cols, rows = 3, 3
    for r in range(rows):
        for c in range(cols):
            x0, y0 = int(W * c / cols), int(H * r / rows)
            x1, y1 = int(W * (c + 1) / cols), int(H * (r + 1) / rows)
            dr.rectangle([x0, y0, x1, y1], outline=(90, 200, 255, 90), width=2)
            lab = "ABCDEFGHI"[r * cols + c] + "区"
            dr.rectangle([x0 + 4, y0 + 4, x0 + 4 + int(len(lab) * f.size * 1.1), y0 + 10 + f.size], fill=(0, 0, 0, 150))
            dr.text((x0 + 8, y0 + 6), lab, fill=(140, 230, 255, 235), font=f)
    # 顶栏
    bar_h = int(f.size * 2.1)
    dr.rectangle([0, 0, W, bar_h], fill=(8, 10, 18, 205))
    head = f"LAAP-dive 屏幕标注 · {info.get('time')} · {info.get('app') or '?'} · {info.get('size')} · {info.get('hash')}"
    dr.text((12, 6), head[:120], fill=(255, 255, 255, 235), font=f)
    # 落款：语义一句话
    summary = info.get("summary") or ""
    if summary:
        band = int(f.size * 2.4)
        y0 = H - band
        dr.rectangle([0, y0, W, H], fill=(8, 10, 18, 205))
        while summary and dr.textlength(summary, font=f) > W - 24:
            summary = summary[:-2]
        dr.text((12, y0 + int(f.size * 0.5)), "看：" + summary, fill=(205, 250, 225, 240), font=f)
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        p = SHOT_DIR / f"annotated-{time.strftime('%Y%m%d-%H%M%S')}.png"
        img.save(p)
        return str(p)
    except Exception as exc:  # noqa: BLE001
        return f"存图失败 {type(exc).__name__}: {exc}"
