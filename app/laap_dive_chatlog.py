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
import logging
from contextlib import closing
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
# 同源 sqlite：对话账本的主存放在这儿（网关 / 控制口 / 内嵌在客户端的 dive / 研究模块 都读写同一个库）
# chat-log.jsonl 保留为“流水兵账”（append-only 备份，兼容旧读法）
DB_FILE = Path(os.environ.get("LAAP_DIVE_DB") or (STATE / "dive.sqlite3"))

_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)
VALID_SOURCES = ("voice", "typed", "proactive", "device", "screen", "system", "task", "lumen", "research")
MAX_TEXT = 4000  # 单条上限；太长的正文截断后保留头尾（日历只做预览，全文在记忆库里）

# ────────── sqlite（同源库）──────────
_DB_READY = False


def _conn():
    import sqlite3  # noqa: PLC0415
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_FILE), timeout=8)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except Exception:
        con.close()
        raise
    return con


def _legacy_rows():
    """Yield valid backup rows without loading a whole ledger into memory."""
    try:
        with LOG_FILE.open("r", encoding="utf-8", errors="replace") as log:
            for line in log:
                try:
                    r = json.loads(line)
                    if not isinstance(r, dict) or not r.get("id") or not r.get("text"):
                        continue
                    yield (str(r["id"]), float(r.get("ts") or 0), str(r.get("date") or ""),
                           str(r.get("time") or ""), str(r.get("role") or ""),
                           str(r["text"]), str(r.get("source") or "system"),
                           str(r.get("session") or ""))
                except (ValueError, TypeError, OverflowError):
                    continue
    except FileNotFoundError:
        return
    except OSError as exc:
        # The backup is optional; the committed SQLite ledger remains usable.
        # No conversation contents or paths in logs.
        _LOG.warning("chatlog backup read failed (%s)", type(exc).__name__)


_INSERT = (
    "INSERT OR IGNORE INTO messages(id,ts,date,time,role,text,source,session) "
    "VALUES (?,?,?,?,?,?,?,?)"
)


def ensure_db() -> bool:
    """Initialize and idempotently reconcile legacy backup rows on process startup."""
    global _DB_READY
    if _DB_READY:
        return True
    try:
        with _LOCK:
            if _DB_READY:
                return True
            with closing(_conn()) as con, con:
                con.execute("""CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY, ts REAL, date TEXT, time TEXT, role TEXT,
                    text TEXT, source TEXT, session TEXT)""")
                con.execute("CREATE INDEX IF NOT EXISTS idx_msg_ts ON messages(ts)")
                con.execute("CREATE INDEX IF NOT EXISTS idx_msg_date ON messages(date)")
                con.execute("""CREATE TABLE IF NOT EXISTS research (
                    id TEXT PRIMARY KEY, ts REAL, q TEXT, title TEXT, depth TEXT,
                    words INTEGER, score REAL, path TEXT)""")
                # Do not skip a nonempty database: older versions could append a
                # JSONL record after a failed SQLite write. Never replace an ID
                # already committed by the authoritative store.
                con.executemany(_INSERT, _legacy_rows())
            _DB_READY = True
        return True
    except Exception as exc:
        _LOG.warning("chatlog primary initialization failed (%s)", type(exc).__name__)
        return False


def _db_insert(rec: Dict[str, Any]) -> bool:
    """Return True only after SQLite commits this new record."""
    if not ensure_db():
        return False
    try:
        with _LOCK:
            with closing(_conn()) as con, con:
                cur = con.execute(_INSERT, (
                    str(rec["id"]), float(rec["ts"]), str(rec["date"]), str(rec["time"]),
                    str(rec["role"]), str(rec["text"]), str(rec["source"]), str(rec["session"])))
                inserted = cur.rowcount == 1
            if not inserted:
                _LOG.warning("chatlog primary insert ignored; record not acknowledged")
            return inserted
    except Exception as exc:
        _LOG.warning("chatlog primary insert failed (%s)", type(exc).__name__)
        return False


def _db_rows(sql: str, args: tuple = ()) -> List[Dict[str, Any]]:
    if not ensure_db():
        return []
    try:
        con = _conn()
        rows = [dict(r) for r in con.execute(sql, args).fetchall()]
        con.close()
        return rows
    except Exception:  # noqa: BLE001
        return []


def research_record(rid: str, q: str, title: str, depth: str = "", words: int = 0,
                    score: Optional[float] = None, path: str = "") -> None:
    """研究稿入库（同源 sqlite 的 research 表）。"""
    if not ensure_db():
        return
    try:
        with _LOCK:
            con = _conn()
            con.execute(
                "INSERT OR REPLACE INTO research(id,ts,q,title,depth,words,score,path) VALUES (?,?,?,?,?,?,?,?)",
                (str(rid), time.time(), str(q)[:2000], str(title)[:200], str(depth),
                 int(words or 0), float(score) if isinstance(score, (int, float)) else None, str(path)))
            con.commit()
            con.close()
    except Exception:  # noqa: BLE001
        pass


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
    # SQLite is authoritative. No positive receipt or backup-only write on failure.
    if not _db_insert(rec):
        return {}
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as exc:  # SQLite already committed; backup is best effort.
        _LOG.warning("chatlog backup append failed (%s)", type(exc).__name__)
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
    """全量读：优先同源 sqlite；库不在/读不到 → 回 jsonl 旧路。"""
    rows = _db_rows("SELECT id,ts,date,time,role,text,source,session FROM messages ORDER BY ts ASC")
    if rows:
        return rows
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
    return {"file": str(DB_FILE), "jsonl": str(LOG_FILE), "count": len(rows), "days": len(days),
            "first": days[0] if days else None, "last": days[-1] if days else None, "by_source": by_source,
            "research": len(_db_rows("SELECT id FROM research"))}
