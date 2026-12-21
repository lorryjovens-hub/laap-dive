# -*- coding: utf-8 -*-
r"""本地语音兜底 —— 不靠云端也能说话。

## 背后是谁

D:\LAAP\laap\agi\voice_audio_server.py（:8762，Python 3.13 + CUDA）早就把「耳朵 + 嗓子」
装在了一台本机服务上：
    ASR  faster-whisper（small/medium，VAD 过滤）
    TTS  Qwen3-TTS 1.7B（faster_qwen3_tts，RTF≈0.22，音色锚定）
  POST /asr        {"b64": <wav base64>, "language": "zh"}   → {"ok":true,"text":"..."}
  POST /voice/tts  {"text": "..."}                            → [4B len][JSON meta][24k PCM s16le]

## 为什么要它

云端 Seeduplex 全双工是首选（真全双工，能打断，延迟低）。但它是「网 + 额度 + 授权」
三件套，任何一环断（今天 API key 没授权、明天限流、后天没网）悬浮球就哑了。
**兜底不是降级产品，是「没网也能把话说完」的底线。** 所以纯 HTTP + 本机服务，
失败就明说哪一环断了。

## 这个模块只做「能用不抛异常」的客户端

    health() / available()
    asr_wav(wav_bytes)  → text
    tts_pcm(text)       → bytes(24k s16le)
    rms(chunk) / pcm16_to_wav(pcm, rate)
"""
from __future__ import annotations

import io
import json
import os
import struct
import time
import wave

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore

BASE = (os.environ.get("LAAP_LOCAL_VOICE_URL") or "http://127.0.0.1:8762").rstrip("/")
_S = None

# 本地 ASR 的领域词（whisper initial_prompt 在服务端写死；这里只决定要不要传）
IN_RATE = 16000
OUT_RATE = 24000


def _sess():
    global _S
    if _S is None:
        s = requests.Session()
        s.trust_env = False          # 环回，不吃 HTTP_PROXY（踩过：代理关了，请求全 ECONNREFUSED）
        _S = s
    return _S


def health(timeout: float = 1.2) -> dict:
    """{"ok":bool,"asr_loaded":bool,"tts_loaded":bool} ；拿不到 → {"ok":False,"error":...}"""
    if requests is None:
        return {"ok": False, "error": "requests 不可用"}
    try:
        r = _sess().get(BASE + "/healthz", timeout=timeout)
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        d = r.json()
        d.setdefault("ok", True)
        return d
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def available() -> bool:
    h = health()
    return bool(h.get("ok")) and bool(h.get("asr_loaded")) and bool(h.get("tts_loaded"))


def pcm16_to_wav(pcm: bytes, rate: int = IN_RATE, channels: int = 1) -> bytes:
    """裸 S16LE → 标准 WAV（服务端 /asr 用 soundfile 读，wav 头最稳）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm)
    return buf.getvalue()


def asr_wav(wav_bytes: bytes, language: str = "zh", timeout: float = 30.0) -> str:
    """WAV → 文字。失败返回空串（调用方说「没听清」）。"""
    import base64 as _b64

    if requests is None or not wav_bytes:
        return ""
    try:
        r = _sess().post(BASE + "/asr", json={"b64": _b64.b64encode(wav_bytes).decode(), "language": language},
                         timeout=(2, timeout))
        if r.status_code != 200:
            return ""
        d = r.json()
        return str(d.get("text") or "").strip() if d.get("ok") else ""
    except Exception:  # noqa: BLE001
        return ""


def _unpack(body: bytes) -> tuple[dict, bytes]:
    if len(body) < 4:
        return {}, b""
    n = int.from_bytes(body[:4], "big")
    try:
        meta = json.loads(body[4:4 + n].decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        meta = {}
    return (meta if isinstance(meta, dict) else {}), body[4 + n:]


def tts_pcm(text: str, timeout: float = 60.0) -> tuple[bytes, dict]:
    """文字 → 24k S16LE PCM。返回 (pcm, meta)。失败 (b"", {"error":...})。"""
    t = (text or "").strip()
    if requests is None or not t:
        return b"", {"error": "空文本"}
    try:
        r = _sess().post(BASE + "/voice/tts", json={"text": t}, timeout=(2, timeout))
        if r.status_code != 200:
            return b"", {"error": f"HTTP {r.status_code}"}
        meta, pcm = _unpack(r.content)
        if meta.get("error"):
            return b"", meta
        return pcm, meta
    except Exception as exc:  # noqa: BLE001
        return b"", {"error": f"{type(exc).__name__}: {exc}"}


def rms(chunk: bytes) -> float:
    """S16LE 小块的能量（0..1 左右，人声 0.02~0.3）。纯 stdlib——不为此引 numpy。"""
    n = len(chunk) // 2
    if n <= 0:
        return 0.0
    try:
        vals = struct.unpack("<" + "h" * n, chunk[: n * 2])
    except Exception:  # noqa: BLE001
        return 0.0
    s = 0.0
    for v in vals:
        x = v / 32768.0
        s += x * x
    return (s / n) ** 0.5


def info() -> dict:
    h = health()
    out = {"base": BASE, "ok": bool(h.get("ok")), "asr_loaded": h.get("asr_loaded"),
           "tts_loaded": h.get("tts_loaded")}
    if h.get("error"):
        out["error"] = h["error"]
    return out
