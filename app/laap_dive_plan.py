# -*- coding: utf-8 -*-
"""LAAP 计划层（PSI 预测 / 需求缺口 / 生成约束 → 这一轮怎么答的「决定」）。

和 drive 的分工：
  drive  = 我现在是哪样的（内驱场：drive/needs/emotion/invariants/关系/陪伴）
  plan   = 这一轮具体怎么办（意图 / 字数上限 / temperature / 检索深度 / 先不先回忆 / 要不要先出计划）

信号来源：relay `laap_before_turn` 返回的认知上下文（drive.laap_ctx() 缓存 45s）——
  里面有引擎给的 [LAAP 生成约束]（如 temperature -0.15、检索深度 12、先给计划）、
  [需求焦点]（competence 缺 0.95…）、Connection/Trust、Attention Focus、认知负载、
  [CONTROL] 深度模式。以前这些只是"贴进 prompt 的一段话"，没人真的照它调参数。
  现在在这里解析成数字，真的去设 temperature / 字数 / 检索深度 / 意图。

不引入任何新的提示词：plan 只是把引擎给的约束和 drive 的场算成一行参数说明。
"""
from __future__ import annotations

import re
from typing import Any, Dict

_DEFAULTS = {"temperature_delta": 0.0, "retrieval_depth": 8, "must_plan": False, "needs_focus": [],
             "connection": 0.0, "trust": 0.0, "attention": "", "load": 0.0, "arousal": 0.3,
             "emotion": "", "deep_mode": False}


def signals(ctx: str = "") -> Dict[str, Any]:
    """把 before_turn 的文本解析成数字/标志。解析不到就是默认值，不抛异常。"""
    t = str(ctx or "")
    out = dict(_DEFAULTS)
    m = re.search(r"temperature\s*([+-]?\d+(?:\.\d+)?)", t)
    if m:
        try:
            out["temperature_delta"] = float(m.group(1))
        except Exception:  # noqa: BLE001
            pass
    m = re.search(r"检索深度\s*(\d+)", t)
    if m:
        try:
            out["retrieval_depth"] = int(m.group(1))
        except Exception:  # noqa: BLE001
            pass
    out["must_plan"] = bool("先给出计划" in t or "先出计划" in t)
    m = re.search(r"\[需求焦点\]\s*([^\n—]+)", t)
    if m:
        out["needs_focus"] = re.findall(r"(\w+)\s*[（(]缺\s*([0-9.]+)", m.group(1))
    m = re.search(r"Connection to Lorry:\s*([0-9.]+)", t)
    if m:
        out["connection"] = float(m.group(1))
    m = re.search(r"Trust:\s*([0-9.]+)", t)
    if m:
        out["trust"] = float(m.group(1))
    m = re.search(r"Attention Focus:\s*(\w+)", t)
    if m:
        out["attention"] = m.group(1).lower()
    m = re.search(r"cognitive_load=([0-9.]+)", t)
    if m:
        out["load"] = float(m.group(1))
    m = re.search(r"Emotion:\s*(\w+)\s*\(arousal=([0-9.]+)\)", t)
    if m:
        out["emotion"] = m.group(1).lower()
        out["arousal"] = float(m.group(2))
    out["deep_mode"] = ("深度模式" in t and "保持思考深度" in t) or ("因果追问" in t)
    return out


def plan(ctx: str | None = None) -> Dict[str, Any]:
    """这一轮怎么办。ctx 不给就现取 drive.laap_ctx()（缓存，不阻塞）。"""
    import laap_dive_drive as D  # noqa: PLC0415

    s = signals(D.laap_ctx() if ctx is None else ctx)
    f = D.field()
    temp = max(0.1, min(0.9, 0.5 + s["temperature_delta"]))
    depth = int(f["depth"])
    if s["deep_mode"]:
        depth = int(round(depth * 1.4)) + 12
    if s["load"] >= 0.5:
        depth = int(round(depth * 0.7))
    depth = max(20, min(320, depth))

    # 意图：谁在喊、缺什么、情绪如何 —— 都是数值条件，不是文案模板
    neg = {"sadness", "fear", "anger", "disgust", "anxiety", "shame"}
    focus_names = [n for n, _ in (s.get("needs_focus") or [])]
    if s.get("emotion") in neg or f.get("emotion") in neg:
        intent = "先接住情绪"
    elif "competence" in focus_names or "certainty" in focus_names or f.get("top") in ("competence", "certainty"):
        intent = "先确认、给依据"
    elif s.get("attention") == "user" and f.get("top") == "relatedness":
        intent = "回应他本人"
    elif "autonomy" in focus_names or f.get("top") == "autonomy":
        intent = "给选择、不替他决定"
    else:
        intent = "回答问题"

    must_recall = bool(f.get("must_recall")) or s["retrieval_depth"] > 8 and f.get("familiarity", 0.0) >= 0.25
    return {"intent": intent, "depth": depth, "temperature": round(temp, 2), "retrieval_depth": s["retrieval_depth"],
            "must_recall": must_recall, "must_plan": s["must_plan"], "deep_mode": s["deep_mode"],
            "connection": s["connection"], "trust": s["trust"], "attention": s["attention"],
            "load": s["load"], "needs_focus": focus_names}


def render(p: Dict[str, Any] | None = None) -> str:
    """一行参数，接在 instructions 后面（模型照参数说，不再靠人设文案）。"""
    d = p or plan()
    bits = [f"意图={d['intent']}", f"字数≤{d['depth']}", f"temperature={d['temperature']}",
            f"检索深度={d['retrieval_depth']}"]
    if d["must_recall"]:
        bits.append("先回忆再说（memory_recall）")
    if d["must_plan"]:
        bits.append("先出计划再动手")
    if d["deep_mode"]:
        bits.append("可多走半步（一个反问或反面）")
    return "[LAAP 计划] " + "；".join(bits)
