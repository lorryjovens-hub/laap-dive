# -*- coding: utf-8 -*-
"""技能自增长：成功跑完的多步任务 → 自动归纳成带槽位的配方 → 下次一句同类话零模型重放。

    lorry：「在 B 站搜一下流浪地球，点第一个视频」
      → 模型调 web_search(query=流浪地球) → open_url(url=...)（好几轮，好几秒）
    归纳：
      example = 原话；slot = 原话里出现过、也出现在工具参数里的那个词（流浪地球）
      template = [web_search(query={{s0}}), ...]
    再来：「在 B 站搜一下三体，点第一个视频」
      → 正则抽出 s0=三体 → 照着模板跑 → 不经过模型，毫秒级开始。

纪律：
  · 只学**成功**的、≥2 步的轨迹；单步工具本来就不慢，不值当固化成配方。
  · 参数里出现**动态值**（长文本/URL/时间）而原话里没有它 → 这条不学（学下来也是错的）。
  · 命中率要能下来：每次重放记 uses/ok；失败多了（fail≥3 且 成功率<50%）自动停用。
  · 永不替代模型：没命中就照旧走模型；命中执行里任何一步失败 → 返回 None 让模型接手。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_SKILLS") or (HERE / "_state" / "dive-skills.json"))
_LOCK = threading.RLock()
MAX_SKILLS = 200

# 这些参数名里的字符串是「用户会变的东西」——出现在原话里就该做槽位
_SLOT_KEYS = {"query", "text", "app_name", "url", "title", "keyword", "name", "q"}
# 动态值特征（没在原话里出现就不能学）
_DYNAMIC_HINT = ("http://", "https://", "www.", "\\")


def _load() -> Dict[str, Any]:
    try:
        d = json.loads(STATE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("skills"), list):
            return d
    except Exception:  # noqa: BLE001
        pass
    return {"skills": []}


def _save(d: Dict[str, Any]) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, STATE)
    except Exception:  # noqa: BLE001
        pass


def _sig(steps: List[Dict[str, Any]]) -> str:
    return "|".join(f"{s.get('name')}({','.join(sorted(str(k) for k in (s.get('args') or {})))})"
                    for s in steps)


def _deep_slot(obj: Any, slot_map: Dict[str, str]):
    """把 obj 里等于某个槽位原值的字符串换成 "{{sN}}"。"""
    if isinstance(obj, dict):
        return {k: _deep_slot(v, slot_map) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_deep_slot(v, slot_map) for v in obj]
    if isinstance(obj, str):
        for val, name in slot_map.items():
            if obj == val:
                return "{{" + name + "}}"
        return obj
    return obj


def _collect_strings(obj: Any, out: List[str]) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _collect_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_strings(v, out)
    elif isinstance(obj, str) and obj:
        out.append(obj)


def observe(text: str, traj: List[Dict[str, Any]], success: bool = True) -> Optional[Dict[str, Any]]:
    """一轮成功之后调用：看这条轨迹值不值得变成配方。返回新学/更新的 skill（或 None）。"""
    if not success or not text:
        return None
    steps = [{"name": str(t.get("name") or ""), "args": dict(t.get("args") or {})}
             for t in (traj or []) if isinstance(t, dict) and t.get("name")]
    if len(steps) < 2 or len(steps) > 12:
        return None
    q = str(text)
    # 槽位：参数里的字符串值，原话里找到（≥2 字）→ 做槽位
    slot_values: List[str] = []
    slot_map: Dict[str, str] = {}
    for s in steps:
        vals: List[str] = []
        _collect_strings(s["args"], vals)
        for v in vals:
            key = str(s["args"]).lower()
            if v in q and len(v) >= 2 and v not in slot_map:
                # 参数名看着像会变的 或 值本身≥2 字 → 当槽位
                name = "s%d" % len(slot_values)
                slot_map[v] = name
                slot_values.append(v)
            elif v.startswith(_DYNAMIC_HINT) or len(v) > 40:
                # 动态值原话里没有 → 这技能学不了（学下来下次一定错）
                if v not in q and ("http" in v or len(v) > 40):
                    return None
    if not slot_values:
        return None   # 没有可变的东西 → 固化成一条死命令没意义
    tpl = [{"name": s["name"], "args": _deep_slot(s["args"], slot_map)} for s in steps]
    sig = _sig(tpl) + "|" + ",".join(slot_values)
    with _LOCK:
        d = _load()
        for sk in d["skills"]:
            if sk.get("sig") == sig:
                sk["hits"] = int(sk.get("hits") or 0) + 1
                sk["updated"] = time.time()
                _save(d)
                return sk
        if len(d["skills"]) >= MAX_SKILLS:
            d["skills"].sort(key=lambda x: -(int(x.get("uses") or 0) + int(x.get("hits") or 0)))
            d["skills"] = d["skills"][: MAX_SKILLS - 1]
        sk = {"id": "sk-%d" % int(time.time() * 1000), "sig": sig, "example": q,
              "slots": slot_values, "template": tpl, "hits": 1, "uses": 0, "ok": 0,
              "created": time.time(), "updated": time.time(), "enabled": True}
        d["skills"].append(sk)
        _save(d)
        return sk


def _match(sk: Dict[str, Any], text: str) -> Optional[Dict[str, str]]:
    """原话的槽位值 → 新话里对应位置的值。用 example 的骨架做一条正则。"""
    ex = str(sk.get("example") or "")
    vals = list(sk.get("slots") or [])
    if not ex or not vals:
        return None
    parts = []
    idx = 0
    for i, v in enumerate(vals):
        k = ex.find(v, idx)
        if k < 0:
            return None
        parts.append(re.escape(ex[idx:k]))
        parts.append("(?P<s%d>.+?)" % i)
        idx = k + len(v)
    parts.append(re.escape(ex[idx:]))
    pat = "^" + "".join(parts) + "$"
    m = re.match(pat, str(text).strip())
    if not m:
        return None
    out = {}
    for i in range(len(vals)):
        out["s%d" % i] = m.group("s%d" % i)
    return out


def _fill(obj: Any, slots: Dict[str, str]) -> Any:
    if isinstance(obj, dict):
        return {k: _fill(v, slots) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, slots) for v in obj]
    if isinstance(obj, str):
        m = re.fullmatch(r"\{\{(s\d+)\}\}", obj)
        if m and m.group(1) in slots:
            return slots[m.group(1)]
        return obj
    return obj


def find(text: str) -> Optional[Dict[str, Any]]:
    """找一条命中的已学技能（连同抽出来的槽位）。"""
    with _LOCK:
        d = _load()
    best = None
    for sk in d["skills"]:
        if not sk.get("enabled", True):
            continue
        slots = _match(sk, text)
        if slots:
            score = len(slots) + int(sk.get("ok") or 0) * 0.01
            if best is None or score > best[0]:
                best = (score, sk, slots)
    if not best:
        return None
    return {"skill": best[1], "slots": best[2]}


def record(tid: str, ok: bool) -> None:
    with _LOCK:
        d = _load()
        for sk in d["skills"]:
            if sk.get("id") == tid:
                sk["uses"] = int(sk.get("uses") or 0) + 1
                if ok:
                    sk["ok"] = int(sk.get("ok") or 0) + 1
                u = sk["uses"]
                o = sk["ok"]
                if u >= 4 and o / max(1, u) < 0.5:
                    sk["enabled"] = False
                _save(d)
                return


def try_apply(text: str, runner=None) -> Optional[Dict[str, Any]]:
    """命中学过的技能 → 照模板跑完。没命中或跑挂 → None（交回模型）。"""
    hit = find(text)
    if not hit:
        return None
    sk, slots = hit["skill"], hit["slots"]
    if runner is None:
        import laap_dive_tools as DT  # noqa: PLC0415
        runner = DT.run_tool
    outs: List[str] = []
    ok = True
    try:
        for st in sk.get("template") or []:
            args = _fill(st.get("args") or {}, slots)
            out = runner(st.get("name"), args)
            outs.append(str(out or "")[:300])
    except Exception as exc:  # noqa: BLE001
        ok = False
        outs.append(f"出错：{type(exc).__name__}: {exc}")
    record(sk["id"], ok)
    if not ok:
        return None
    return {"skill": sk["id"], "reply": "；".join(x for x in outs if x).strip() or "好了。",
            "tools": [s.get("name") for s in sk.get("template") or []]}


def list_text() -> str:
    with _LOCK:
        d = _load()
    if not d["skills"]:
        return "还没学会什么技能。"
    lines = []
    for sk in sorted(d["skills"], key=lambda x: -(int(x.get("uses") or 0)))[:20]:
        lines.append(f"{sk['id']}｜用 {sk.get('uses', 0)} 成 {sk.get('ok', 0)}｜例：{str(sk.get('example'))[:40]}")
    return "\n".join(lines)
