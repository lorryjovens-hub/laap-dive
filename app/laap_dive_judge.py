# -*- coding: utf-8 -*-
"""「该不该说」的判官 —— 给主动观察加一层会看场合的脑子。

规则（v1）只会认字：标题里有「错误」就说。这有两个毛病：
  · 他自己在修的东西也带「错误」两个字 → 它以为出了新事
  · 规则不会看「他正在专注写代码」这类场合

判官只做一件事：拿到这一屏的信息 + 想说的那句话，回一个 speak 是/否 + 一句更像人说的话。
用的是文字脑同一把 key（设置里的视觉模型），只在这一刻有话说时才调（很少）→ 成本可忽略。
任何一步失败都退回规则原判：**判官不能成为说不了话的理由。**
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict

import requests

JUDGE_SYSTEM = (
    "你是 Aris，正安静地看着 lorry 的电脑屏幕。规则已经觉得「也许该说句话」，现在由你判断到底该不该开口。\n"
    "原则：极度克制。他在专注做事时不要打扰；没话找话一律不说。只有这三种值得开口："
    "① 屏幕上明显出错而他可能没注意 ② 他停在同一屏很久像卡住了 ③ 有明确有用的提醒。\n"
    "若开口，只说一句不超过 24 字的中文，带一个他能接的动作（如「要我看看吗」）；不要寒暄，不要叹气。\n"
    "只输出 JSON：{\"speak\": true 或 false, \"line\": \"...\", \"why\": \"八个字以内\"}"
)


def _cands() -> list:
    """判官用 decide 角色（laap_dive_roles）：本机 qwen4 → 旧 vision 配置 → DeepSeek 备胎。"""
    try:
        import laap_dive_roles as RL  # noqa: PLC0415
        cs = RL.candidates("decide")
        if cs:
            return cs
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        v = S.load().get("vision") or {}
        return [{"base": str(v.get("base") or "https://api.deepseek.com/v1").rstrip("/"),
                 "model": str(v.get("model") or "deepseek-flash"), "api_key": S.effective_vision_key()}]
    except Exception:  # noqa: BLE001
        return []


def _cfg() -> tuple[str, str, str]:
    cs = _cands()
    if not cs:
        return "", "", ""
    c = cs[0]
    return c.get("base", ""), c.get("model", ""), c.get("api_key", "")


def _parse(text: str) -> Dict[str, Any] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return None
    return d if isinstance(d, dict) else None


def judge(situation: Dict[str, Any], draft: str, timeout: float = 10.0) -> Dict[str, Any]:
    """返回 {"speak": bool, "line": str, "why": str, "via": "llm"|"fallback"}。"""
    cs = [c for c in _cands() if c.get("base") and c.get("model") and (c.get("api_key") or "localhost" in c["base"] or "127.0.0.1" in c["base"])]
    if not cs:
        return {"speak": True, "line": draft, "why": "无可用模型，按规则", "via": "fallback"}
    sit = json.dumps({k: v for k, v in situation.items() if k in (
        "kind", "app", "title", "same_for_s", "summary", "local_hour", "since_last_spoke_min")},
        ensure_ascii=False)
    user = f"当前情形：{sit}\n规则想说的话：{draft}\n该说吗？"
    status = 0
    for c in cs:
        base, model, key = c.get("base", "").rstrip("/"), c.get("model", ""), c.get("api_key") or ""
        try:
            r = requests.post(base + "/chat/completions",
                              headers={"Authorization": "Bearer " + key},
                              json={"model": model, "temperature": 0.2, "max_tokens": 160,
                                    "messages": [{"role": "system", "content": JUDGE_SYSTEM},
                                                 {"role": "user", "content": user}]},
                              timeout=timeout)
            status = r.status_code
            if r.status_code != 200:
                continue  # 404/402/连接不行 → 换下一个候选
            txt = (((r.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            d = _parse(txt)
            if d is None or "speak" not in d:
                return {"speak": True, "line": draft, "why": "判官没给 JSON，按规则", "via": "fallback"}
            speak = bool(d.get("speak"))
            line = str(d.get("line") or "").strip()[:60] or draft
            return {"speak": speak, "line": (line if speak else ""), "why": str(d.get("why") or "")[:30],
                    "via": "llm", "by": f"{c.get('source')}:{model}"}
        except Exception as exc:  # noqa: BLE001
            status = type(exc).__name__
            continue
    return {"speak": True, "line": draft, "why": f"判官 {status}，按规则", "via": "fallback"}
