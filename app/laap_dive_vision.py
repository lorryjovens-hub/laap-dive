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


def _ask_vision(jpeg: bytes, question: str, timeout: float = 45.0) -> str:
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
            {"role": "system", "content": _SYS},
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
