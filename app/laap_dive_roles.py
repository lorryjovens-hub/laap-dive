# -*- coding: utf-8 -*-
"""五角色模型路由 —— 借 DeskDive `src/models/catalog.rs` 的 Catalog / RoutePlan。

DeskDive 的想法：系统不是一个「大模型」，而是五个角色各找各的模型——
    speech（听/说）· brain（主脑）· decide（快判断）· motor（落地动作）· verify（复核）
LAAP-dive 以前把「视觉」「文字脑」「主动判断」全指到同一个 vision 配置上，
换一次模型要到处改。这里把角色摊开：每个角色一条 Route，取不到就向下回落。

  candidates("brain") -> [ {role, base, model, api_key, source}, ... ]
      source: settings（用户在设置页填的）→ local（本机 Ollama 的 qwen4）→ legacy（旧的 vision 配置）
  resolve("brain")    -> 第一个可用候选

铁律（抄 DeskDive 的注释）：通用端点永不悄悄顶替一个不存在的模型名——候选是明写的，
title 里谁是谁一目了然，调用失败会顺着 candidates 往下试，并在返回值里写清楚用的是哪个。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

import laap_dive_settings as S

ROLES = ("speech", "brain", "decide", "motor", "verify")

# 本机 Ollama 的 Qwen4（35B-A3B，MoE：35B 总参 / 3B 激活），OpenAI 兼容口。
QWEN4_LOCAL = {"base": "http://127.0.0.1:11434/v1", "model": "qwen4:35b-a3b", "api_key": ""}
# 云端备胎：DeepSeek（旧主脑，deepseek-flash；key 在 settings.vision / _state/llm_keys.json）
DEEPSEEK_CLOUD = {"base": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": ""}

_LOCAL_HINTS = ("127.0.0.1", "localhost", ":11434")


def _is_local(base: str) -> bool:
    b = (base or "").lower()
    return any(h in b for h in _LOCAL_HINTS)


def _norm(role: str, d: Dict[str, Any], source: str) -> Dict[str, str]:
    base = str(d.get("base") or "").rstrip("/")
    model = str(d.get("model") or "").strip()
    key = str(d.get("api_key") or "").strip()
    if base and _is_local(base) and not key:
        key = "ollama"  # Ollama 不校验，但 OpenAI SDK 要一个非空 Authorization
    return {"role": role, "base": base, "model": model, "api_key": key, "source": source}


def _usable(c: Dict[str, str]) -> bool:
    if not c.get("base") or not c.get("model"):
        return False
    # 本地端点不需要 key；远端必须带 key
    return _is_local(c["base"]) or bool(c.get("api_key"))


_CACHE = {"t": 0.0, "tags": {}}


def _ollama_root(base: str) -> str:
    """http://127.0.0.1:11434/v1 → http://127.0.0.1:11434（Ollama 自己的 /api/* 不在 /v1 下）。"""
    b = (base or "").rstrip("/")
    return b[:-3].rstrip("/") if b.endswith("/v1") else b


def _ollama_tags(base: str = "http://127.0.0.1:11434") -> Dict[str, int]:
    """{模型名: 字节数}（10 秒缓存）。问不到就空 dict。"""
    import time as _t
    if _t.time() - _CACHE["t"] < 10 and _CACHE["tags"]:
        return _CACHE["tags"]
    try:
        import json as _json
        import urllib.request
        with urllib.request.urlopen(_ollama_root(base) + "/api/tags", timeout=1.5) as r:
            d = _json.loads(r.read().decode("utf-8"))
        tags = {m.get("name", ""): int(m.get("size") or 0) for m in (d.get("models") or [])}
    except Exception:  # noqa: BLE001
        tags = {}
    _CACHE["t"] = _t.time()
    _CACHE["tags"] = tags
    return tags


def _avail_bytes() -> int:
    """可用内存字节。打包版的 python 里没装 psutil（只装了 webview/bs4）→ 回落 ctypes/GlobalMemoryStatusEx。"""
    try:
        import psutil  # noqa: PLC0415
        return int(psutil.virtual_memory().available)
    except Exception:  # noqa: BLE001
        pass
    try:  # Windows：kernel32.GlobalMemoryStatusEx
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = _MS()
        m.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return int(m.ullAvailPhys)
    except Exception:  # noqa: BLE001
        pass
    try:  # linux
        for line in open("/proc/meminfo", encoding="utf-8"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except Exception:  # noqa: BLE001
        pass
    return 0


def local_room(model: str, base: str) -> tuple:
    """本机 Ollama 有没有这个模型、内存装不装得下。

    装不下就不去加载——把 36GB 的模型塞进 32GB 的机器会把整台机拖进 swap（2026-12-21 实测过）。
    返回 (能不能用, 原因)。
    """
    if not ollama_alive(base):
        return False, "Ollama 没在跑"
    tags = _ollama_tags(base)
    size = tags.get(model) or tags.get(model + ":latest") or 0
    if not size:
        return False, "模型没下载"
    avail = _avail_bytes()
    if avail and avail < size * 1.05:
        return False, f"内存不够（模型 {size / 1e9:.0f}GB / 可用 {avail / 1e9:.0f}GB）"
    return True, "ok"



def candidates(role: str = "brain") -> List[Dict[str, str]]:
    """按优先级给出这个角色可用的模型路线（可能有零条）。"""
    s = S.load()
    out: List[Dict[str, str]] = []
    seen = set()

    def add(d: Dict[str, Any], source: str) -> None:
        if not isinstance(d, dict) or not d.get("model"):
            return
        c = _norm(role, d, source)
        k = (c["base"], c["model"])
        if c["base"] and k not in seen:
            seen.add(k)
            out.append(c)

    models = s.get("models") or {}
    # 1) 设置页里给这个角色明写的（优先级最高）
    if role in models:
        add(models[role], "settings")

    # 2) 本机 Qwen4（brain/decide/verify 默认走它）——但要先过「装得下」这一关
    if role in ("brain", "decide", "verify"):
        q = dict(QWEN4_LOCAL)
        q.update({k: v for k, v in (models.get("qwen4") or {}).items() if v})
        ok, why = local_room(q["model"], q["base"])
        if ok:
            add(q, "local")
        else:
            _CACHE["blocked" + role] = why

    # 3) 旧的 vision 配置 + 云端 DeepSeek 备胎（brain/decide/verify 用）
    if role in ("brain", "decide", "verify"):
        v = s.get("vision") or {}
        if v.get("model"):
            add({"base": v.get("base") or DEEPSEEK_CLOUD["base"],
                 "model": v.get("model") or DEEPSEEK_CLOUD["model"],
                 "api_key": S.effective_vision_key()}, "legacy")
        add({"base": DEEPSEEK_CLOUD["base"], "model": DEEPSEEK_CLOUD["model"],
             "api_key": S.effective_vision_key()}, "cloud")

    return [c for c in out if _usable(c)]


def resolve(role: str = "brain") -> Dict[str, str] | None:
    c = candidates(role)
    return c[0] if c else None


def describe() -> Dict[str, Any]:
    """面板 / 自检用：每个角色现在会落到哪条路线。"""
    out: Dict[str, Any] = {}
    for r in ROLES:
        cs = candidates(r)
        out[r] = {"primary": (cs[0]["source"] + ":" + cs[0]["model"]) if cs else None,
                  "n": len(cs),
                  "chain": [f'{c["source"]}:{c["model"]}' for c in cs],
                  "local_blocked": _CACHE.get("blocked" + r) or ""}
    return out


def ollama_alive(base: str = "http://127.0.0.1:11434") -> bool:
    """本机 Ollama 在不在（不下载模型，只问一句 /api/tags）。"""
    try:
        import urllib.request
        with urllib.request.urlopen(_ollama_root(base) + "/api/tags", timeout=1.5) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def has_model(model: str, base: str = "http://127.0.0.1:11434") -> bool:
    """Ollama 里有没有这个模型（如 qwen4:35b-a3b）。"""
    tags = _ollama_tags(base)
    return model in tags or (model + ":latest") in tags


if __name__ == "__main__":
    import json as _json
    print(_json.dumps(describe(), ensure_ascii=False, indent=1))
    print("ollama_alive:", ollama_alive(), "| qwen4:", has_model(QWEN4_LOCAL["model"]))
    print("env:", {k: v for k, v in os.environ.items() if "LAAP_DIVE" in k})
