# -*- coding: utf-8 -*-
"""静默快捷通道 —— 命中本地口令就直接动手，不问模型、不回话、不写对话。

DeepDive 的语音会话里，本地快捷指令（音量 / 静音 / 标签页 / 缩放 / 滚轮 / 播放暂停…）
走的是「先抢答、直接做」：命中后不会把这句话送去模型，也不会回一句话，只是把正在
说/想的那一轮停掉，做完就继续听。见 DocWorkBox/DeepDive `index.js` 的 quickAction 段。

这里把这条语义抽成独立的一小层，供语音网关（本地轮次 + 云端全双工）共用：

    plan(text)          -> None | 计划（只看设置与口令，不执行）
    execute(plan)       -> {"ok", "plan", "action", "ms", "error"}
    run(text)           -> None | execute(plan)（一步到位）

- 先看设置 `voice.quick_silent`（默认开）；关掉时整条静默快捷不生效，交回快脑。
- 只认 `laap_dive_actions.try_quick` 能确定的口令（含「再来一点」的 30 秒上下文）。
- 动作失败时返回 ok=False，由调用方决定回落给模型；这里不吞错误。
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional


def enabled() -> bool:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return bool((S.load().get("voice") or {}).get("quick_silent", True))
    except Exception:  # noqa: BLE001
        return True


def plan(text: str, *, enabled_override: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """看这句话是不是静默快捷；是就返回计划（不执行）。"""
    is_on = enabled() if enabled_override is None else bool(enabled_override)
    if not is_on:
        return None
    try:
        import laap_dive_actions as A  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None
    try:
        found = A.try_quick(text)
    except Exception:  # noqa: BLE001
        return None
    if found is None:
        return None
    if not isinstance(found, dict):
        return None
    return found


def execute(plan: Dict[str, Any]) -> Dict[str, Any]:
    """执行一个 plan；永远返回带 ok / error 的字典。"""
    action = str(plan.get("action") or plan.get("kind") or "")
    started = time.monotonic()
    try:
        import laap_dive_actions as A  # noqa: PLC0415
        result = A.do(plan)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    elapsed = int((time.monotonic() - started) * 1000)
    ok = bool((result or {}).get("ok"))
    return {
        "ok": ok,
        "plan": plan,
        "action": action,
        "ms": elapsed,
        "error": "" if ok else str((result or {}).get("error") or "快捷动作失败"),
    }


def run(text: str, *, enabled_override: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """尝试静默执行一条口令：不是本地口令（或静默关了）返回 None，交回快脑。"""
    found = plan(text, enabled_override=enabled_override)
    if found is None:
        return None
    return execute(found)
