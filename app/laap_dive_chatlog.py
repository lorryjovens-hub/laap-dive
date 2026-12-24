# -*- coding: utf-8 -*-
"""LAAP-dive 的对话账本（本地，append-only）——日历小窗「过去的聊天记录」的数据源。

为什么单独有一本账：
  以前语音轮次只写进 LAAP 长期记忆（memory-gate，语义检索用），按「哪一天说过什么」查不出来；
  打字那条路根本不落盘；硬件客户端（小智）的对话在 ~/.laap/dialog/dialog.db，又是另一本。
  日历要的是**按天翻**，不是「按相似度想起」——所以这里一行一轮、纯追加、永不覆盖。

记录形状（一行一个 json）：
  {"id": "...", "ts": 1797..., "date": "2026-12-20", "time": "22:31:05",
   "role": "user"|"aris", "text": "...", "source": "voice"|"typed"|"proactive"|"device"|"screen",
   "session": "..."}

别的数据源（硬件客户端 dialog.db）不进这本账，由 laap_dive_history 合并读取——两本账各有主人。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
LOG_FILE = Path(os.environ.get("LAAP_DIVE_CHATLOG") or (STATE / "chat-log.jsonl"))

_LOCK = threading.Lock()
VALID_SOURCES = ("voice", "typed", "proactive", "device", "screen", "system", "task", "lumen")
MAX_TEXT = 4000  # 单条上限；太长的正文截断后保留头尾（日历只做预览，全文在记忆库里）


def _clip(text: str) -> str:
    t = (text or "").strip()
    if len(t) <= MAX_TEXT:
        return t
    return t[: MAX_TEXT - 200] + " …（截断）… " + t[-160:]


def _clean(text: Any) -> str:
    # 控制字符 / 换行会破坏日历里的一行预览，统一压成单行
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    while "  " in s:
        s = s.replace("  ", " ")
    return s


def record(role: str, text: str, source: str = "voice", session: str = "", ts: Optional[float] = None,
           date: Optional[str] = None, time_s: Optional[str] = None) -> Dict[str, Any]:
    """写一行。role=user|aris，source=voice|typed|proactive|device|screen|system。"""
    ts = float(ts if ts is not None else time.time())
    dt = datetime.fromtimestamp(ts)
    rec = {
        "id": "c_" + uuid.uuid4().hex[:10],
        "ts": round(ts, 3),
        "date": date or dt.strftime("%Y-%m-%d"),
        "time": time_s or dt.strftime("%H:%M:%S"),
        "role": "user" if role == "user" else ("aris" if role in ("aris", "assistant", "bot") else str(role)),
        "text": _clip(_clean(text)),
        "source": source if source in VALID_SOURCES else "system",
        "session": session or "",
    }
    if not rec["text"]:
        return {}
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        return {}
    return rec


def record_turn(user: str, reply: str, source: str = "voice", session: str = "",
                ts: Optional[float] = None) -> List[Dict[str, Any]]:
    """一轮 = 两条（用户一条、aris 一条）。返回写下的记录。"""
    out = []
    t0 = ts if ts is not None else time.time()
    if (user or "").strip():
        r = record("user", user, source=source, session=session, ts=t0)
        if r:
            out.append(r)
    if (reply or "").strip():
        r = record("aris", reply, source=source, session=session, ts=t0 + 0.001)
        if r:
            out.append(r)
    return out


def load_all() -> List[Dict[str, Any]]:
    """全量读（坏行跳过，不因一行坏拦住整本账）。"""
    out: List[Dict[str, Any]] = []
    try:
        with _LOCK:
            if not LOG_FILE.exists():
                return out
            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(r, dict) and r.get("text") and r.get("date"):
                        out.append(r)
    except Exception:  # noqa: BLE001
        return out
    out.sort(key=lambda r: float(r.get("ts") or 0))
    return out


def day_list(date: str) -> List[Dict[str, Any]]:
    return [r for r in load_all() if str(r.get("date")) == str(date)]


def day_counts() -> Dict[str, int]:
    """{日期: 条数}。日历上哪天有对话就靠它。"""
    d: Dict[str, int] = {}
    for r in load_all():
        k = str(r.get("date"))
        d[k] = d.get(k, 0) + 1
    return d


def recent(n: int = 20) -> List[Dict[str, Any]]:
    return load_all()[-int(n):]


def stats() -> Dict[str, Any]:
    rows = load_all()
    by_source: Dict[str, int] = {}
    for r in rows:
        s = str(r.get("source") or "?")
        by_source[s] = by_source.get(s, 0) + 1
    days = sorted({r.get("date") for r in rows if r.get("date")})
    return {"file": str(LOG_FILE), "count": len(rows), "days": len(days),
            "first": days[0] if days else None, "last": days[-1] if days else None, "by_source": by_source}
