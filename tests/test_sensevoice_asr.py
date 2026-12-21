# -*- coding: utf-8 -*-
"""SenseVoice 本地转写（laap_dive_localvoice.asr_engine = auto|server|sensevoice）单测。

不加载真模型（用假 recognizer 验路由与解码）：验的是「选哪条路、模型不在时退哪」。
真模型端到端见 docs/2026-12-22_DeepDive集成.md 的命令。

跑法：python tests/test_sensevoice_asr.py
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import types
import wave
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="laap_dive_ft_"))
os.environ["LAAP_DIVE_SETTINGS"] = str(TMP / "dive-settings.json")
os.environ.pop("LAAP_DIVE_ASR_ENGINE", None)
os.environ.pop("LAAP_DIVE_SENSEVOICE_DIR", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import laap_dive_localvoice as LV  # noqa: E402

PASS = 0


def chk(cond: bool, name: str) -> None:
    global PASS
    if not cond:
        raise AssertionError("FAIL " + name)
    PASS += 1
    print("  ✓", name)


class _FakeStream:
    def __init__(self):
        self.rate = 0
        self.n = 0
        self.result = types.SimpleNamespace(text="")

    def accept_waveform(self, rate, samples):
        self.rate = int(rate)
        self.n = len(samples)


class _FakeRec:
    def __init__(self):
        self.decoded = 0

    def create_stream(self):
        return _FakeStream()

    def decode_stream(self, stream):
        self.decoded += 1
        stream.result = types.SimpleNamespace(text="今天天气不错")


def _wav(seconds: float = 0.2, rate: int = 16000) -> bytes:
    return LV.pcm16_to_wav(b"\x00\x00" * int(rate * seconds), rate)


def main() -> int:
    # 1) 模型目录优先级：env 优先
    svdir = TMP / "sv"
    os.environ["LAAP_DIVE_SENSEVOICE_DIR"] = str(svdir)
    chk(LV.sensevoice_dir() == svdir, "LAAP_DIVE_SENSEVOICE_DIR 生效")

    # 1b) 没写 env 时：在候选里找第一个真有模型文件的（打包版 LAAP_ROOT 指向包目录也能找到本机模型）
    empty, full = TMP / "empty", TMP / "full"
    full.mkdir(parents=True, exist_ok=True)
    (full / LV.SV_MODEL_FILE).write_bytes(b"x")
    (full / LV.SV_TOKENS_FILE).write_bytes(b"x")
    os.environ.pop("LAAP_DIVE_SENSEVOICE_DIR")
    orig_cands = LV._sensevoice_candidates
    LV._sensevoice_candidates = lambda: [empty, full]
    chk(LV.sensevoice_dir() == full, "候选里优先选真有模型的那个")
    LV._sensevoice_candidates = lambda: [empty]
    chk(LV.sensevoice_dir() == empty, "候选都没有 → 返回首选路径给错误信息")
    LV._sensevoice_candidates = orig_cands
    os.environ["LAAP_DIVE_SENSEVOICE_DIR"] = str(svdir)   # 指回空目录，下面验「模型不在」

    # 2) 模型不在 → sensevoice_ready False，原因点名目录
    ok, why = LV.sensevoice_ready()
    chk(ok is False and "模型不在" in why, "无模型时 sensevoice_ready=False")

    # 3) auto + 无模型 → 走 server
    calls = {"server": 0, "sv": 0}
    orig_server, orig_sv = LV._asr_server, LV._asr_sensevoice
    LV._asr_server = lambda w, lang="zh", timeout=30.0: (calls.__setitem__("server", calls["server"] + 1) or "服务端转写", "")
    r = LV.asr_wav_verbose(_wav(), engine="auto")
    chk(r["engine"] == "server" and r["text"] == "服务端转写" and calls["server"] == 1, "auto 无模型 → server")

    # 4) engine=sensevoice 且无模型 → 不悄悄回落 server，明说原因
    LV._asr_server = lambda w, lang="zh", timeout=30.0: ("不该走到这里", "")
    r = LV.asr_wav_verbose(_wav(), engine="sensevoice")
    chk(r["engine"] == "sensevoice" and r["text"] == "" and "模型不在" in r["error"], "sensevoice 无模型 → 明说原因不回落")

    # 5) 假 recognizer + 就绪 → auto/sensevoice 都走 SenseVoice，出字
    fake = _FakeRec()
    LV._sensevoice_recognizer = lambda: (fake, "")
    LV.sensevoice_ready = lambda: (True, "")
    r = LV.asr_wav_verbose(_wav(), engine="auto")
    chk(r["engine"] == "sensevoice" and r["text"] == "今天天气不错" and r["error"] == "", "auto 有模型 → sensevoice 出字")
    chk(fake.decoded == 1, "decode_stream 被调用一次")

    # 6) 显式 server 在模型就绪时仍只走 server
    LV._asr_server = lambda w, lang="zh", timeout=30.0: ("只走服务端", "")
    r = LV.asr_wav_verbose(_wav(), engine="server")
    chk(r["engine"] == "server" and r["text"] == "只走服务端", "engine=server 不被 SenseVoice 抢路")

    # 7) 解码：16k 单声道 0.2s → 3200 样本、rate=16000
    rate, samples = LV._wav_to_float(_wav(0.2))
    chk(rate == 16000 and len(samples) == 3200, "_wav_to_float 16k 单声道样本数正确")

    # 8) 立体声混单声道
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes((b"\x00\x40" * 2) * 100)   # 100 帧 双声道
    rate, samples = LV._wav_to_float(buf.getvalue())
    chk(len(samples) == 100 and rate == 16000, "立体声被混成单声道")

    # 9) auto：SenseVoice 没出字 → 退 server 再试一次
    class _EmptyRec(_FakeRec):
        def decode_stream(self, stream):
            stream.result = types.SimpleNamespace(text="   ")
    LV._sensevoice_recognizer = lambda: (_EmptyRec(), "")
    LV._asr_server = lambda w, lang="zh", timeout=30.0: ("退回服务端", "")
    r = LV.asr_wav_verbose(_wav(), engine="auto")
    chk(r["engine"] == "server" and r["text"] == "退回服务端", "auto 空结果 → 退 server")

    # 10) 空音频
    r = LV.asr_wav_verbose(b"", engine="auto")
    chk(r["text"] == "" and r["error"] == "空音频", "空音频不报错")

    # 11) asr_engine 来自设置文件
    LV._asr_server = orig_server
    import laap_dive_settings as S  # noqa: E402
    S.save({"voice": {"asr_engine": "server"}})
    chk(LV.asr_engine() == "server", "设置 voice.asr_engine 生效")
    os.environ["LAAP_DIVE_ASR_ENGINE"] = "sensevoice"
    chk(LV.asr_engine() == "sensevoice", "环境变量优先于设置")
    os.environ.pop("LAAP_DIVE_ASR_ENGINE")
    S.save({"voice": {"asr_engine": "bogus"}})
    chk(LV.asr_engine() == "auto", "非法值回落 auto")

    # 12) info() 带 asr_engine / sensevoice 段
    info = LV.info()
    chk(info.get("asr_engine") == "auto" and isinstance(info.get("sensevoice"), dict) and "ready" in info["sensevoice"], "info() 带 asr_engine/sensevoice")

    # 13) 设置公开视图带 asr_engine 与 sensevoice_ready（密钥不回显）
    pv = S.public_view()
    chk("asr_engine" in pv["voice"] and "sensevoice_ready" in pv["voice"]["local"], "public_view 暴露 asr_engine")

    print(f"\nALL PASS ({PASS})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
