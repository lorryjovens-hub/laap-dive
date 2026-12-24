# -*- coding: utf-8 -*-
"""LAAP-dive 的眼睛：看屏幕、看摄像头、看图。

为什么不是「本地视觉模型转一句话」：语音模型（Seeduplex）不能看图，但看图要的是
「看到 + 一起想」。所以这里把截图压小，直接送多模态模型（默认 deepseek-flash，
input 支持 image）——它连图带问题一起答，2 秒左右（实测 2.2s）。

对外三个：
  see_screen(question)  截当前屏幕 → 问一句 → 回答（给语音模型念）
  see_camera(question)  拍一张摄像头 → 问一句 → 回答（「被要求时才看」）
  see_image(path, question)  看一个图片文件（浏览器截图等）

只返回文字。图片不落盘（除非调用方自己存），不写日志里的图。
"""
from __future__ import annotations

import base64
import io
import os
import time
from pathlib import Path
from typing import Optional

import requests

import laap_dive_settings as S

HERE = Path(__file__).resolve().parent
SHOT_DIR = Path(os.environ.get("LAAP_DIVE_SHOT_DIR") or (HERE / "_state" / "dive-shots"))
CAMERA_INDEX = int(os.environ.get("LAAP_DIVE_CAMERA", "0"))

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/151.0 Safari/537.36"
)
_SYS = (
    "你是 Aris 的眼睛。你看到的是 lorry 电脑的屏幕（或摄像头画面、或一张图片）。"
    "用中文口语回答，2 到 4 句、不超过 90 字：先说最重要的（他在干什么/屏幕上有什么/有没有报错或异样），"
    "再补一句有用的细节。不要念 markdown、不要列表。看不清就直说看不清，不要编。"
)


def _resize_jpeg(img, max_edge: int = 1024, quality: int = 72) -> bytes:
    w, h = img.size
    scale = min(1.0, max_edge / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _ask_vision(jpeg: bytes, question: str, timeout: float = 45.0, system: str | None = None) -> str:
    cfg = S.load().get("vision") or {}
    base = str(cfg.get("base") or "https://api.deepseek.com/v1").rstrip("/")
    model = str(cfg.get("model") or "deepseek-flash")
    key = S.effective_vision_key()
    if not key:
        return "视觉模型没 key（设置里没填，llm_keys.json 里也没有）。"
    q = (question or "").strip() or "屏幕上是什么？他现在在做什么？"
    b64 = base64.b64encode(jpeg).decode("ascii")
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system or _SYS},
            {"role": "user", "content": [
                {"type": "text", "text": q},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
            ]},
        ],
        "max_tokens": 2000,   # deepseek-flash 是推理模型：reasoning tokens 也算在 max_tokens 里（420 时只剩 ~35 给正文，会空）
        "reasoning_effort": "low",
    }
    try:
        r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key}, json=body, timeout=timeout)
        if r.status_code >= 400:
            return f"视觉模型调用失败（HTTP {r.status_code}）：{r.text[:120]}"
        d = r.json()
        text = ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        text = text.strip()
        if not text:  # 偶尔 reasoning 把预算吃光：再给一次机会（更宽预算）
            body["max_tokens"] = 3000
            r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key}, json=body, timeout=timeout)
            d = r.json()
            text = (((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return text or "看到了画面，但没说出什么。"
    except Exception as exc:  # noqa: BLE001
        return f"视觉模型不可达（{type(exc).__name__}: {exc}）"


_LOCATE_SYS = (
    "你在 lorry 的电脑屏幕上找东西。只看这张截图，只输出一个 JSON，不要别的话："
    "{\"found\": true, \"x\": 0.42, \"y\": 0.31, \"text\": \"你在那个位置看到的内容\"}。"
    "x、y 是归一化坐标（0~1，相对整张图：左上角 0,0，右下角 1,1），指向那个元素（按钮/输入框/文字）的中心。"
    "找不到就 {\"found\": false}。"
)


def locate_on_screen(target: str, timeout: float = 30.0) -> dict:
    """在当前屏幕上找 target 的屏幕坐标（物理像素）。

    给 click(label) 用：Chromium / WinUI 的 UIA 树是空的（实测 0 个控件），
    UIA 找不到时只能靠眼睛 —— 截屏 → 多模态模型 → 归一化坐标 → 乘回物理像素。
    返回 {"ok": True, "x": int, "y": int, "text": str} 或 {"ok": False, "error": str}。
    """
    t = str(target or "").strip()
    if not t:
        return {"ok": False, "error": "要找什么？"}
    try:
        from PIL import ImageGrab  # noqa: PLC0415

        img = ImageGrab.grab()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"截屏失败（{type(exc).__name__}: {exc}）"}
    W, H = img.size
    jpeg = _resize_jpeg(img, max_edge=1280, quality=70)
    cfg = S.load().get("vision") or {}
    base = str(cfg.get("base") or "https://api.deepseek.com/v1").rstrip("/")
    model = str(cfg.get("model") or "deepseek-flash")
    key = S.effective_vision_key()
    if not key:
        return {"ok": False, "error": "视觉模型没 key"}
    b64 = base64.b64encode(jpeg).decode("ascii")
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": _LOCATE_SYS},
            {"role": "user", "content": [
                {"type": "text", "text": f"屏幕整图 {W}x{H} 像素。要找的东西：「{t}」。它在哪？"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
            ]},
        ],
        "max_tokens": 2000,   # deepseek-flash 是推理模型：预算给小了全花在 reasoning 上，content 是空的
        "reasoning_effort": "low",
    }
    try:
        r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key}, json=body, timeout=timeout)
        if r.status_code >= 400:
            return {"ok": False, "error": f"视觉模型 HTTP {r.status_code}"}
        d = r.json()
        text = (((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        if not text:
            body["max_tokens"] = 3000
            r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key}, json=body, timeout=timeout)
            d = r.json()
            text = (((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"视觉模型不可达（{type(exc).__name__}: {exc}）"}
    import json as _j
    import re as _re
    hit = None
    m = _re.search(r"\{[^{}]*\}", text)
    if m:
        try:
            hit = _j.loads(m.group(0))
        except Exception:  # noqa: BLE001
            hit = None
    if not isinstance(hit, dict):
        return {"ok": False, "error": f"模型没回 JSON：{text[:80]}"}
    if not hit.get("found"):
        return {"ok": False, "error": f"屏幕上没看到「{t}」"}
    try:
        x = int(float(hit.get("x")) * W)
        y = int(float(hit.get("y")) * H)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": f"坐标看不懂：{hit}"}
    return {"ok": True, "x": x, "y": y, "text": str(hit.get("text") or t)}


def cursor_pos() -> tuple[Optional[tuple[int, int]], str]:
    """鼠标现在在屏幕哪儿（物理像素）；拿到 (x, y)，拿不到 (None, why)。"""
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 已经设过也会返回非 0，忽略
        except Exception:  # noqa: BLE001
            pass
        pt = wintypes.POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return None, "GetCursorPos 失败"
        return (int(pt.x), int(pt.y)), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


_POINTER_SYS = (
    "你是 Aris 的眼睛，正在看 lorry 鼠标指针指着的那一小块屏幕。"
    "图中央的红色十字准星就是鼠标尖端的准确位置——要回答的「这个/这里」就是准星点到的那个东西。"
    "用中文口语回答，1 到 3 句、不超过 70 字：先直接说准星指的是什么，再说它现在是什么状态/能干什么。"
    "不要念 markdown、不要列表。看不清就直说看不清，不要猜。"
)


def _mark_pointer(img, cx: int, cy: int, half: int):
    """在裁出来的块上画红准星（正中 = 鼠标位置），让模型知道「这里」到底在哪。"""
    try:
        from PIL import ImageDraw  # noqa: PLC0415

        d = ImageDraw.Draw(img)
        w, h = img.size
        r = max(10, int(min(w, h) * 0.055))
        t = max(2, int(min(w, h) * 0.012))
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 40, 40), width=t)
        d.line((cx - r - 6, cy, cx - max(2, r // 3), cy), fill=(255, 40, 40), width=t)
        d.line((cx + max(2, r // 3), cy, cx + r + 6, cy), fill=(255, 40, 40), width=t)
        d.line((cx, cy - r - 6, cx, cy - max(2, r // 3)), fill=(255, 40, 40), width=t)
        d.line((cx, cy + max(2, r // 3), cx, cy + r + 6), fill=(255, 40, 40), width=t)
    except Exception:  # noqa: BLE001
        pass
    return img


def look_here(question: str = "", radius: int = 0, save: bool = False) -> str:
    """视觉指针：看鼠标指的那个东西。

    鼠标停在哪 → 以它为中心裁一块（整屏 11% 见方，可用 radius 覆盖）→ 放大到 ~720px
    → 画红准星标出鼠标尖端 → 多模态模型回答 lorry 的问题。
    比 see_screen 精准（小范围放大 + 有准星），也比实时视频帧快（单次 1~3 秒）。
    """
    if not S.enabled("vision"):
        return "视觉能力被关了（右键设置里打开）。"
    pos, err = cursor_pos()
    if not pos:
        return f"拿不到鼠标位置（{err}）。"
    try:
        from PIL import ImageGrab  # noqa: PLC0415
        import ctypes  # noqa: PLC0415

        try:
            full = ImageGrab.grab(all_screens=True)  # 整个虚拟桌面：鼠标在副屏上也看得到
        except TypeError:  # 老版 Pillow 没 all_screens
            full = ImageGrab.grab()
        u32 = ctypes.windll.user32
        vx, vy = int(u32.GetSystemMetrics(76)), int(u32.GetSystemMetrics(77))
        vw, vh = int(u32.GetSystemMetrics(78)), int(u32.GetSystemMetrics(79))
    except Exception as exc:  # noqa: BLE001
        return f"截屏失败（{type(exc).__name__}: {exc}）"
    W, H = full.size
    if not W or not H:
        return "截屏是空的。"
    # 坐标：虚拟屏原点可能为负（副屏在主屏左侧）；进程未声明 DPI aware 时鼠标坐标是逻辑像素
    if not vw or not vh:
        vx, vy, vw, vh = 0, 0, W, H
    scale = W / float(vw) if vw else 1.0
    px = int(round((pos[0] - vx) * scale))
    py = int(round((pos[1] - vy) * scale))
    px = max(0, min(W - 1, px))
    py = max(0, min(H - 1, py))
    try:
        half = int(radius) if int(radius or 0) > 0 else int(max(60, min(0.30, 0.11) * min(W, H)))
    except Exception:  # noqa: BLE001
        half = int(0.11 * min(W, H))
    half = max(48, min(half, 240))  # 多屏拼起来很大，上限 240：看的还是鼠标身边那一小块
    l = max(0, px - half)
    t = max(0, py - half)
    r = min(W, px + half)
    b = min(H, py + half)
    if r - l < 24 or b - t < 24:
        return "鼠标在屏幕边缘，看不到什么。"
    crop = full.crop((l, t, r, b))
    cx, cy = px - l, py - t
    # 放大到短边 ~360 以上（小字更清楚），不超过 900
    cw, ch = crop.size
    target = 720
    k = target / float(max(1, min(cw, ch)))
    k = max(1.0, min(3.0, k))
    if k > 1.01:
        from PIL import Image  # noqa: PLC0415

        crop = crop.resize((max(1, int(cw * k)), max(1, int(ch * k))), Image.Resampling.LANCZOS)
        cx, cy = int(cx * k), int(cy * k)
    crop = _mark_pointer(crop, cx, cy, max(crop.size) // 2)
    jpeg = _resize_jpeg(crop, 896, 78)
    if save:
        try:
            SHOT_DIR.mkdir(parents=True, exist_ok=True)
            (SHOT_DIR / f"here-{time.strftime('%H%M%S')}.jpg").write_bytes(jpeg)
        except Exception:  # noqa: BLE001
            pass
    q = (question or "").strip() or "鼠标指的这个是什么？"
    return _ask_vision(jpeg, q, system=_POINTER_SYS)


def see_screen(question: str = "", save: bool = False) -> str:
    """看当前屏幕（主显示器）。"""
    if not S.enabled("vision"):
        return "视觉能力被关了（右键设置里打开）。"
    try:
        from PIL import ImageGrab  # noqa: PLC0415

        img = ImageGrab.grab()
    except Exception as exc:  # noqa: BLE001
        return f"截屏失败（{type(exc).__name__}: {exc}）"
    jpeg = _resize_jpeg(img)
    if save:
        try:
            SHOT_DIR.mkdir(parents=True, exist_ok=True)
            (SHOT_DIR / f"screen-{time.strftime('%H%M%S')}.jpg").write_bytes(jpeg)
        except Exception:  # noqa: BLE001
            pass
    return _ask_vision(jpeg, question)


def _grab_camera() -> tuple[Optional[bytes], str]:
    try:
        import cv2  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return None, f"摄像头库不可用（{type(exc).__name__}）"
    order = [CAMERA_INDEX] + [i for i in (0, 1, 2) if i != CAMERA_INDEX]
    last = ""
    for idx in order:
        cap = None
        try:
            cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
            if not cap or not cap.isOpened():
                last = f"index {idx} 打不开"
                continue
            ok, frame = False, None
            for _ in range(5):  # 头两帧常是黑的，多读几帧
                ok, frame = cap.read()
                if ok and frame is not None:
                    break
            if not ok or frame is None:
                last = f"index {idx} 读不到帧"
                continue
            from PIL import Image  # noqa: PLC0415

            img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            return _resize_jpeg(img, 896, 72), ""
        except Exception as exc:  # noqa: BLE001
            last = f"index {idx} {type(exc).__name__}"
        finally:
            try:
                if cap is not None:
                    cap.release()
            except Exception:  # noqa: BLE001
                pass
    return None, last or "没找到摄像头"


def see_camera(question: str = "") -> str:
    """拍一张摄像头画面再看。"""
    if not S.enabled("camera"):
        return "摄像头能力被关了（右键设置里打开）。"
    jpeg, err = _grab_camera()
    if jpeg is None:
        return f"摄像头没拍成：{err}"
    q = (question or "").strip() or "摄像头里拍到了什么？有没有人、人在做什么？"
    return _ask_vision(jpeg, q)


def see_image(path: str, question: str = "") -> str:
    """看一个本地图片文件。"""
    if not S.enabled("vision"):
        return "视觉能力被关了。"
    p = Path(str(path or ""))
    if not p.exists():
        return f"图片不存在：{path}"
    try:
        from PIL import Image  # noqa: PLC0415

        img = Image.open(p)
        jpeg = _resize_jpeg(img)
    except Exception as exc:  # noqa: BLE001
        return f"图片读不了（{type(exc).__name__}: {exc}）"
    return _ask_vision(jpeg, question)


if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else "screen"
    q = " ".join(sys.argv[2:])
    if cmd == "camera":
        print(see_camera(q))
    elif cmd == "image" and len(sys.argv) > 2:
        print(see_image(sys.argv[2], " ".join(sys.argv[3:])))
    else:
        print(see_screen(q))
