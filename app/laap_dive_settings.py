# -*- coding: utf-8 -*-
"""LAAP-dive 的设置（右键悬浮球弹出的那个面板写的就这里）。

一份 json 放在 `_state/dive-settings.json`，网关、工具、控制口、面板都读它：
  capabilities  能力胶囊开关（vision/camera/browser/brain/recipes/image/video/hana/pi）
  vision        看图用的多模态模型（base / model / api_key）
  gateway       浏览器侧连的 ws 地址
  hana          HanaAgent 本地服务器（base / token）——「开启会话」用的那一头

约定：写了就立刻生效（读的时候带 mtime 缓存，改文件即可），不用重启。
没写过的项取默认值；api_key 留空则回落到 D:\\LAAP\\_state\\llm_keys.json 的 DEEPSEEK_API_KEY。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

HERE = Path(__file__).resolve().parent
LAAP = Path(os.environ.get("LAAP_ROOT") or r"D:\LAAP")
SETTINGS_FILE = Path(os.environ.get("LAAP_DIVE_SETTINGS") or (HERE / "_state" / "dive-settings.json"))

DEFAULTS: Dict[str, Any] = {
    "capabilities": {
        "vision": True,   # 看屏幕 / 看摄像头 / 看图
        "camera": True,   # 摄像头
        "browser": True,  # Playwright 浏览器托管
        "brain": True,    # 慢脑 / 子智能体
        "recipes": True,  # 任务记忆（常用任务程序化执行）
        "image": True,    # 生图
        "video": True,    # 生视频
        "hana": True,     # Hana 会话
        "pi": True,       # LAAP-PI coding agent
        "proactive": True,  # 主动观察（看屏幕，该说话时说一句）
    },
    "vision": {"base": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": ""},
    # 语音：engine = auto(云端优先，连不上自动转本地) / cloud(只云端 Seeduplex) / local(只用本机 :8762)
    #       asr_engine = auto(有 SenseVoice 模型就用它，否则 :8762 faster-whisper) / server / sensevoice
    #       quick_silent = 静默快捷：语音里的本地口令（静音/音量/标签页/缩放…）直接执行，不问模型、不回话
    "voice": {"api_key": "", "engine": "auto", "asr_engine": "auto", "local_barge_in": False, "speculation": True,
              "quick_silent": True},
    # LAAP 打通总开关（都是可关的——关了就真的不调、不注入、不写记忆）
    "laap": {"bridge": True, "skills": True, "prefs": True},
    # 主动观察（与 laap_dive_proactive.DEFAULTS 同名同义）
    "proactive": {"enabled": True, "deep": False, "judge": True, "min_gap": 180, "idle_min": 12},
    "gateway": {"ws_url": "ws://127.0.0.1:8814", "control_url": "http://127.0.0.1:8815"},
    "hana": {"base": "", "token": ""},   # base 留空 → 读 D:\LAAP\server-info.json
    "browser": {"headless": False},
    # 五角色模型路由（laap_dive_roles）：留空 = 用内置路线（brain→本机 qwen4 → 云端备胎）
    "models": {"brain": {"base": "", "model": "", "api_key": ""},
               "decide": {"base": "", "model": "", "api_key": ""},
               "verify": {"base": "", "model": "", "api_key": ""}},
    # 安全门（laap_dive_guard）：standard=只拦危险动作 / confirm_all=动手前都要点头 / dry_run=只说不做
    "guard": {"mode": "standard", "calm_ms": 300, "repeat_window_s": 8.0, "takeover_pause": True},
}

_LOCK = threading.Lock()
_CACHE: Dict[str, Any] = {"mtime": -1.0, "data": None}

# 设置里敏感字段不进日志、不回显给界面（面板只看「有没有填」）
_SECRET_FIELDS = {"vision.api_key", "hana.token"}


def _deep_merge(base: Dict[str, Any], over: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = json.loads(json.dumps(base))
    if not isinstance(over, dict):
        return out
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _read() -> Dict[str, Any]:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def load(force: bool = False) -> Dict[str, Any]:
    """当前生效设置 = 默认值深合并文件内容。mtime 变了才重读。"""
    with _LOCK:
        try:
            m = SETTINGS_FILE.stat().st_mtime
        except OSError:
            m = 0.0
        if not force and _CACHE["data"] is not None and _CACHE["mtime"] == m:
            return _CACHE["data"]
        data = _deep_merge(DEFAULTS, _read())
        _CACHE.update({"mtime": m, "data": data})
        return data


def save(patch: Dict[str, Any]) -> Dict[str, Any]:
    """部分更新（深合并）。返回合并后的完整设置。"""
    with _LOCK:
        cur = _read()
        merged = _deep_merge(cur, patch)
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, SETTINGS_FILE)
        _CACHE["mtime"] = -1.0
        _CACHE["data"] = None
    return load(force=True)


def enabled(name: str) -> bool:
    caps = (load().get("capabilities") or {})
    return bool(caps.get(name, True))


def set_capability(name: str, on: bool) -> Dict[str, Any]:
    return save({"capabilities": {name: bool(on)}})


def public_view() -> Dict[str, Any]:
    """给面板看的设置：密钥只回 has_key，不回明文。"""
    d = load()
    v = d.get("vision") or {}
    h = d.get("hana") or {}
    vc = d.get("voice") or {}
    try:
        import laap_dive_localvoice as LV  # noqa: PLC0415
        lv = LV.info()
    except Exception:  # noqa: BLE001
        lv = {"ok": False}
    return {
        "capabilities": dict(d.get("capabilities") or {}),
        "vision": {"base": v.get("base") or "", "model": v.get("model") or "",
                   "has_key": bool(effective_vision_key())},
        "voice": {"has_key": bool(effective_voice_key()),
                  "engine": str(vc.get("engine") or "auto"),
                  "asr_engine": str(vc.get("asr_engine") or "auto"),
                  "local_barge_in": bool(vc.get("local_barge_in")),
                  "speculation": bool(vc.get("speculation", True)),
                  "quick_silent": bool(vc.get("quick_silent", True)),
                  "local": {"ok": bool(lv.get("ok")), "asr_loaded": bool(lv.get("asr_loaded")),
                            "tts_loaded": bool(lv.get("tts_loaded")),
                            "sensevoice_ready": bool((lv.get("sensevoice") or {}).get("ready"))}},
        "laap": dict(d.get("laap") or {}),
        "proactive": dict(d.get("proactive") or {}),
        "gateway": dict(d.get("gateway") or {}),
        "hana": {"base": h.get("base") or "", "token_set": bool(effective_hana()[1]),
                 "effective_base": effective_hana()[0]},
        "browser": dict(d.get("browser") or {}),
        "models": _models_public(d),
        "guard": dict(d.get("guard") or {}),
    }


def _models_public(d: Dict[str, Any]) -> Dict[str, Any]:
    """models 三块：base/model 回明文，api_key 只回 has_key。附路由解析结果（面板上直接能看出现在用哪个模型）。"""
    m = d.get("models") or {}
    out: Dict[str, Any] = {}
    for role in ("brain", "decide", "verify"):
        r = m.get(role) or {}
        out[role] = {"base": r.get("base") or "", "model": r.get("model") or "",
                     "has_key": bool(r.get("api_key"))}
    try:
        import laap_dive_roles as RL  # noqa: PLC0415
        out["resolved"] = RL.describe()
    except Exception:  # noqa: BLE001
        pass
    return out


def effective_vision_key() -> str:
    k = ((load().get("vision") or {}).get("api_key") or "").strip()
    if k:
        return k
    env = (os.environ.get("LAAP_DIVE_VISION_KEY") or "").strip()
    if env:
        return env
    try:
        d = json.loads((LAAP / "_state" / "llm_keys.json").read_text(encoding="utf-8"))
        return str(d.get("DEEPSEEK_API_KEY") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def effective_voice_key() -> str:
    """语音（Seeduplex）key：设置 → 环境变量 → _state/seed3-voice.key。"""
    k = ((load().get("voice") or {}).get("api_key") or "").strip()
    if k:
        return k
    env = (os.environ.get("LAAP_DIVE_VOLC_API_KEY") or "").strip()
    if env:
        return env
    try:
        return (LAAP / "_state" / "seed3-voice.key").read_text("utf-8").strip()
    except Exception:  # noqa: BLE001
        return ""


def effective_hana() -> tuple[str, str]:
    """(base, token)：设置没写就读 D:\\LAAP\\server-info.json（HanaAgent 本地服务器登记）。"""
    h = load().get("hana") or {}
    base = str(h.get("base") or "").strip().rstrip("/")
    tok = str(h.get("token") or "").strip()
    if not base or not tok:
        try:
            info = json.loads((LAAP / "server-info.json").read_text(encoding="utf-8"))
            base = base or f"http://127.0.0.1:{info.get('port', 44437)}"
            tok = tok or str(info.get("token") or "")
        except Exception:  # noqa: BLE001
            pass
    return base, tok
