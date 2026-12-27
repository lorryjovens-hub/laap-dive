# -*- coding: utf-8 -*-
"""模型清单（设置页下拉列表的后端）。

为什么要有它：设置页以前把模型名写死成一个 input（deepseek-flash 之类），换 provider 就得手敲。
现在：
  1) 真实清单：用当前 base + key 打 OpenAI 兼容的 GET {base}/models（/v1/models），取 data[].id
  2) 拿不到（没网/没 key/超时）→ 按 host 给一份内置候选（只当兜底，不是写死的唯一来源）
  3) 每个 role（vision / brain / code）用各自设置里的 base 与 key
结果带 300 秒缓存（同 base），面板可以 refresh=1 强制刷新。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any, Dict, List

_CACHE: Dict[str, Any] = {}
_LOCK = threading.Lock()
_TTL = 300.0

# 兜底候选（只在这些 host 上才有意义；真实清单永远以 /models 为准）
_FALLBACK = {
    "deepseek": ["deepseek-chat", "deepseek-reasoner", "deepseek-flash"],
    "volces": ["doubao-seed-1-6-vision", "doubao-seed-1-6-250615", "doubao-1-5-pro-32k-250115"],
    "siliconflow": ["Qwen/Qwen2.5-VL-72B-Instruct", "Qwen/Qwen3-235B-A22B", "deepseek-ai/DeepSeek-V3"],
    "bigmodel": ["glm-4v-flash", "glm-4.5", "glm-4-plus"],
    "openrouter": ["google/gemini-2.5-flash", "openai/gpt-4o-mini", "anthropic/claude-3.5-sonnet"],
}


def _fallback_for(base: str) -> List[str]:
    b = (base or "").lower()
    for k, v in _FALLBACK.items():
        if k in b:
            return list(v)
    return []


def _get_json(url: str, key: str, timeout: float = 6.0) -> Any:
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + (key or ""),
        "User-Agent": "laap-dive-models",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _live(base: str, key: str) -> List[str]:
    """GET {base}/models（OpenAI 兼容）。也兼容 Ollama 的 /api/tags。"""
    base = (base or "").rstrip("/")
    if not base:
        return []
    # ollama: base 形如 http://127.0.0.1:11434/v1 → 根是去掉 /v1
    root = base[:-3] if base.endswith("/v1") else base
    if "11434" in root or "ollama" in root:
        try:
            d = _get_json(root + "/api/tags", "")
            out = [str(m.get("name") or "") for m in (d.get("models") or [])]
            return [x for x in out if x]
        except Exception:  # noqa: BLE001
            pass
    try:
        d = _get_json(base + "/models", key)
        ids = [str(m.get("id") or "") for m in (d.get("data") or []) if isinstance(m, dict)]
        ids = [x for x in ids if x]
        if ids:
            return sorted(set(ids))[:80]
    except Exception:  # noqa: BLE001
        pass
    return []


def _role_conn(role: str) -> tuple[str, str, str]:
    """(base, key, current_model) —— 按 role 从设置里拿。"""
    import laap_dive_settings as S  # noqa: PLC0415

    d = S.load()
    if role == "vision":
        v = d.get("vision") or {}
        return str(v.get("base") or "https://api.deepseek.com/v1"), S.effective_vision_key(), str(v.get("model") or "")
    if role == "brain":
        m = ((d.get("models") or {}).get("brain") or {})
        base = str(m.get("base") or "").strip()
        key = str(m.get("api_key") or "").strip()
        model = str(m.get("model") or "")
        if not base:  # 留空 = 跟视觉那份（同一把 key 的 deepseek）
            v = d.get("vision") or {}
            base = str(v.get("base") or "https://api.deepseek.com/v1")
            key = key or S.effective_vision_key()
        return base, key, model
    if role == "code":
        c = d.get("code") or {}
        prov = str(c.get("provider") or "deepseek")
        v = d.get("vision") or {}
        base = str(v.get("base") or "https://api.deepseek.com/v1") if "deepseek" in prov.lower() else ""
        key = str(c.get("api_key") or "").strip() or (S.effective_vision_key() if "deepseek" in prov.lower() else "")
        return base, key, str(c.get("model") or "")
    return "", "", ""


def models_for(role: str = "vision", refresh: bool = False) -> Dict[str, Any]:
    """给设置页下拉列表用：{role, base, models, source(live/fallback), model, ts}。"""
    base, key, model = _role_conn(role)
    now = time.time()
    ck = role + "|" + base
    if not refresh:
        with _LOCK:
            hit = _CACHE.get(ck)
            if hit and (now - hit.get("ts", 0)) < _TTL:
                return dict(hit)
    models = _live(base, key)
    source = "live" if models else "fallback"
    if not models:
        models = _fallback_for(base)
    out = {"ok": True, "role": role, "base": base, "model": model, "models": models, "source": source, "ts": now}
    with _LOCK:
        _CACHE[ck] = dict(out)
    return out
