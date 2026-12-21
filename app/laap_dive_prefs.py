# -*- coding: utf-8 -*-
"""积累 lorry 的喜好 —— 从对话里提炼「关于他」的稳态事实，写进 LAAP 长期记忆。

## 和三处已有存储的分工

  chat-log.jsonl     这本账记「说过什么」（原文，按天翻）
  LAAP 记忆库(vault) 记「发生过什么」（情景记忆，语义检索）
  本文件            记「他是个什么样的人」（偏好/习惯/口味 → 浓缩成十几条，每轮注入上下文）

只有这一层会被每轮注入 system prompt，所以它必须**短、准、少**。
判据：能三个月后还成立（「他讨厌 emoji 当图标」），不是今天的事（「他刚问了股票」）。
写进去的每条同时走 relay 的 laap_remember（带 [lorry偏好] 前缀）——记忆库那边不丢原文溯源。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import requests

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
FILE = Path(os.environ.get("LAAP_DIVE_PROFILE") or (STATE / "dive-profile.json"))

MAX_PREFS = 24
EVERY_N = 6          # 每 6 轮聊天提炼一次
MAX_LAST = 10        # 只再送最近 10 条给他看（防重复）
_LOCK = threading.Lock()

SYSTEM = (
    "你在替 Aris 整理「关于 lorry 的长期偏好」清单。读最近一段对话，只挑**三个月后仍然成立**的事实：\n"
    "他的口味/审美、工作习惯、忌讳、家庭或角色关系、常用说法、长期目标。今天偶然提到的东西不算。\n"
    "已有的条目不要重复（换个说法也不行）。没有新的就返回空数组。\n"
    "每条不超过 30 字，中文，第三人称（「lorry 不喜欢…」「lorry 习惯…」）。\n"
    '只输出 JSON 数组：["...", "..."]'
)


def _cfg() -> tuple[str, str, str]:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        v = S.load().get("vision") or {}
        base = str(v.get("base") or "https://api.deepseek.com/v1").rstrip("/")
        model = str(v.get("model") or "deepseek-flash")
        return base, model, S.effective_vision_key()
    except Exception:  # noqa: BLE001
        return "", "", ""


def load() -> Dict[str, Any]:
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return {"prefs": list(d.get("prefs") or []), "processed": int(d.get("processed") or 0),
                    "updated_at": d.get("updated_at") or 0}
    except Exception:  # noqa: BLE001
        pass
    return {"prefs": [], "processed": 0, "updated_at": 0}


def save(st: Dict[str, Any]) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FILE)
    except Exception:  # noqa: BLE001
        pass


def profile_text(max_n: int = 16) -> str:
    prefs = load().get("prefs") or []
    if not prefs:
        return ""
    return "关于 lorry 的长期偏好（你记得的）：\n" + "\n".join("· " + p for p in prefs[-max_n:])


def _parse_list(txt: str) -> List[str]:
    m = re.search(r"\[.*\]", txt or "", re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return []
    return [str(x).strip()[:60] for x in arr if isinstance(x, (str, int, float)) and str(x).strip()]


def extract_once() -> Dict[str, Any]:
    """读最近对话 → 提炼新偏好 → 合并去重 → 写盘 + 写 LAAP 记忆。"""
    try:
        import laap_dive_settings as _S  # noqa: PLC0415
        if not bool((_S.load().get("laap") or {}).get("prefs", True)):
            return {"ok": True, "skipped": True, "new": 0, "why": "prefs off"}
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_chatlog as CL  # noqa: PLC0415
        rows = CL.load_all()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "chatlog 读不到"}
    st = load()
    total = len(rows)
    if total <= int(st.get("processed") or 0) and total > 0:
        # 账本没变多
        pass
    if total - int(st.get("processed") or 0) < EVERY_N:
        return {"ok": True, "skipped": True, "new": 0}
    base, model, key = _cfg()
    if not key:
        return {"ok": False, "error": "no_key"}
    tail = rows[-MAX_LAST:]
    convo = "\n".join(f"{r.get('role')}: {str(r.get('text') or '')[:300]}" for r in tail)
    user = "已有条目：\n" + "\n".join("· " + p for p in st["prefs"]) + "\n\n最近对话：\n" + convo
    try:
        r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key},
                          json={"model": model, "temperature": 0.2, "max_tokens": 500,
                                "messages": [{"role": "system", "content": SYSTEM},
                                             {"role": "user", "content": user}]}, timeout=20)
        if r.status_code != 200:
            return {"ok": False, "error": f"model {r.status_code}"}
        txt = (((r.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    fresh = _parse_list(txt)
    prefs = list(st["prefs"])
    added: List[str] = []
    for p in fresh:
        if p and p not in prefs and len(prefs) < MAX_PREFS:
            prefs.append(p)
            added.append(p)
    st["prefs"] = prefs
    st["processed"] = total
    st["updated_at"] = time.time()
    save(st)
    if added:
        try:
            import laap_dive_laap as LB  # noqa: PLC0415
            for p in added:
                LB.get_bridge().remember("[lorry偏好] " + p, importance=0.75)
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "new": len(added), "prefs": len(prefs), "added": added}


def maybe_extract() -> None:
    """后台调用：拿不到锁就直接走（别排队）。"""
    if not _LOCK.acquire(blocking=False):
        return
    try:
        extract_once()
    except Exception:  # noqa: BLE001
        pass
    finally:
        _LOCK.release()
