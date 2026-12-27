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
import threading
import time
import wave
from pathlib import Path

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
    """能不能接管。warming 也算：端口已开，模型在后台加载，请求在加载锁上等。"""
    h = health()
    if not h.get("ok"):
        return False
    if h.get("warming"):
        return True
    return bool(h.get("asr_loaded")) and bool(h.get("tts_loaded"))


def pcm16_to_wav(pcm: bytes, rate: int = IN_RATE, channels: int = 1) -> bytes:
    """裸 S16LE → 标准 WAV（服务端 /asr 用 soundfile 读，wav 头最稳）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm)
    return buf.getvalue()


# ────────────────────────── 转写引擎：server / sensevoice ──────────────────────────
#
# 两种耳朵：
#   server      :8762 的 faster-whisper（已有；要那台服务在跑）
#   sensevoice  : sherpa-onnx + SenseVoice small int8（模型 239MB，无服务、进程内跑）
# 为什么加第二种：:8762 是单点，它一挂本地语音就没耳朵了。SenseVoice 直接在
# 本进程里加载模型，不依赖别的服务；模型不在就退回 server，不假装有。
# 选项：设置 voice.asr_engine = auto(有模型走 SenseVoice，否则 server) / server / sensevoice

SV_MODEL_FILE = "model.int8.onnx"
SV_TOKENS_FILE = "tokens.txt"
SV_LOCK = threading.Lock()
SV_RECOG = None
SV_LAST_ERROR = ""


def _voice_settings() -> dict:
    try:
        import laap_dive_settings as _S  # noqa: PLC0415
        return (_S.load().get("voice") or {})
    except Exception:  # noqa: BLE001
        return {}


def asr_engine() -> str:
    """当前选的转写引擎：auto | server | sensevoice。环境变量优先（测试/排障用）。"""
    e = (os.environ.get("LAAP_DIVE_ASR_ENGINE") or "").strip().lower()
    if not e:
        e = str(_voice_settings().get("asr_engine") or "auto").strip().lower()
    return e if e in ("auto", "server", "sensevoice") else "auto"


def _sensevoice_candidates() -> list[Path]:
    """模型可能在哪：<LAAP_ROOT>/models/sense-voice → D:\\LAAP\\models\\sense-voice → ~/.laap/models/sense-voice。

    为什么要多条：打包版启动器会把 LAAP_ROOT 指到 D:\\LAAP\\dist\\laap-dive（包自己的目录），
    而模型是装在本机 D:\\LAAP\\models 里的——只认 LAAP_ROOT 会让包版看不到模型。
    """
    out: list[Path] = []
    roots: list[Path] = []
    env_root = (os.environ.get("LAAP_ROOT") or "").strip()
    if env_root:
        roots.append(Path(env_root))
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        roots.append(_P.laap_root())
    except Exception:  # noqa: BLE001
        pass
    roots.append(Path.home() / ".laap")
    for r in roots:
        p = r / "models" / "sense-voice"
        if p not in out:
            out.append(p)
    return out


def sensevoice_dir() -> Path:
    """模型目录：LAAP_DIVE_SENSEVOICE_DIR 写了就只认它（指错了就该报错，不悄悄找别的）；
    没写就在候选里找第一个真有模型文件的，都没有则返回首选路径（给错误信息用）。"""
    env = (os.environ.get("LAAP_DIVE_SENSEVOICE_DIR") or "").strip()
    if env:
        return Path(env)
    cands = _sensevoice_candidates()
    for d in cands:
        if (d / SV_MODEL_FILE).is_file() and (d / SV_TOKENS_FILE).is_file():
            return d
    return cands[0]


def sensevoice_ready() -> tuple[bool, str]:
    """(能不能用, 原因)。只查文件与模块在不在——不在这里加载模型。"""
    d = sensevoice_dir()
    model, tokens = d / SV_MODEL_FILE, d / SV_TOKENS_FILE
    if not model.is_file() or not tokens.is_file():
        return False, f"模型不在 {d}（缺 {SV_MODEL_FILE} 或 {SV_TOKENS_FILE}）"
    try:
        import sherpa_onnx  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return False, f"sherpa_onnx 不可用：{type(exc).__name__}"
    return True, ""


def _sensevoice_recognizer():
    """懒加载单例。返回 (recognizer, error)。"""
    global SV_RECOG, SV_LAST_ERROR
    if SV_RECOG is not None:
        return SV_RECOG, ""
    ok, why = sensevoice_ready()
    if not ok:
        SV_LAST_ERROR = why
        return None, why
    with SV_LOCK:
        if SV_RECOG is not None:
            return SV_RECOG, ""
        try:
            import sherpa_onnx  # noqa: PLC0415
            d = sensevoice_dir()
            SV_RECOG = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(d / SV_MODEL_FILE), tokens=str(d / SV_TOKENS_FILE),
                num_threads=4, language="auto", use_itn=True,
            )
            SV_LAST_ERROR = ""
            return SV_RECOG, ""
        except Exception as exc:  # noqa: BLE001
            SV_LAST_ERROR = f"{type(exc).__name__}: {exc}"
            return None, SV_LAST_ERROR


def _wav_to_float(wav_bytes: bytes):
    """WAV → (rate, float32 samples)。只认 16-bit PCM；多声道取均值混单声道。"""
    import numpy as np  # noqa: PLC0415
    with wave.open(io.BytesIO(wav_bytes), "rb") as r:
        if r.getsampwidth() != 2:
            raise ValueError("只支持 16-bit PCM WAV")
        rate = r.getframerate()
        ch = r.getnchannels()
        pcm = r.readframes(r.getnframes())
    x = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
    if ch > 1:
        x = x[: len(x) - len(x) % ch].reshape(-1, ch).mean(axis=1)
    return rate, x


def _asr_sensevoice(wav_bytes: bytes) -> tuple[str, str]:
    """进程内 SenseVoice 转写。返回 (text, error)。"""
    rec, err = _sensevoice_recognizer()
    if rec is None:
        return "", err
    try:
        rate, samples = _wav_to_float(wav_bytes)
        if samples.size == 0:
            return "", "空音频"
        with SV_LOCK:                     # 一个 recognizer 不并发 decode
            stream = rec.create_stream()
            stream.accept_waveform(rate, samples)
            rec.decode_stream(stream)
            text = str(stream.result.text or "").strip()
        return text, ""
    except Exception as exc:  # noqa: BLE001
        return "", f"{type(exc).__name__}: {exc}"


def _asr_server(wav_bytes: bytes, language: str = "zh", timeout: float = 30.0) -> tuple[str, str]:
    import base64 as _b64

    if requests is None:
        return "", "requests 不可用"
    try:
        r = _sess().post(BASE + "/asr", json={"b64": _b64.b64encode(wav_bytes).decode(), "language": language},
                         timeout=(2, timeout))
        if r.status_code != 200:
            return "", f"HTTP {r.status_code}"
        d = r.json()
        if not d.get("ok"):
            return "", str(d.get("error") or "server said not ok")
        return str(d.get("text") or "").strip(), ""
    except Exception as exc:  # noqa: BLE001
        return "", f"{type(exc).__name__}: {exc}"


def asr_wav_verbose(wav_bytes: bytes, language: str = "zh", timeout: float = 30.0, engine: str | None = None) -> dict:
    """WAV → {"text", "engine", "error"}。engine=None 用设置。auto: SenseVoice 就绪走它，否则 server。"""
    if not wav_bytes:
        return {"text": "", "engine": "", "error": "空音频"}
    eng = (engine or asr_engine()).lower()
    if eng == "sensevoice":
        text, err = _asr_sensevoice(wav_bytes)
        return {"text": text, "engine": "sensevoice", "error": err}
    if eng == "auto":
        ok, _why = sensevoice_ready()
        if ok:
            text, _err = _asr_sensevoice(wav_bytes)
            if text:
                return {"text": text, "engine": "sensevoice", "error": ""}
            # SenseVoice 没出字（静音/单独失败）→ 退 server 再试一次
        text, err = _asr_server(wav_bytes, language, timeout)
        return {"text": text, "engine": "server", "error": err}
    text, err = _asr_server(wav_bytes, language, timeout)
    return {"text": text, "engine": "server", "error": err}


def asr_wav(wav_bytes: bytes, language: str = "zh", timeout: float = 30.0) -> str:
    """WAV → 文字。失败返回空串（调用方说「没听清」）。"""
    return str(asr_wav_verbose(wav_bytes, language, timeout).get("text") or "")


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
    sv_ok, sv_why = sensevoice_ready()
    out = {"base": BASE, "ok": bool(h.get("ok")), "asr_loaded": h.get("asr_loaded"),
           "tts_loaded": h.get("tts_loaded"), "warming": bool(h.get("warming")),
           "asr_engine": asr_engine(),
           "sensevoice": {"ready": sv_ok, "dir": str(sensevoice_dir()), "reason": sv_why}}
    if h.get("error"):
        out["error"] = h["error"]
    return out
