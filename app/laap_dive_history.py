# -*- coding: utf-8 -*-
"""LAAP-dive 历史视图：把「这本 dive 账本」和「硬件客户端的对话库」合成一条时间线。

    日历小窗要的两件事：
      month(y, m)  → 这个月里哪些天有对话、各有几条（日历打点）
      day("2026-12-20") → 那天的全部轮次（按时间排）

两本账，各有主人，这里只做读合并：
  · laap_dive_chatlog  _state/chat-log.jsonl        —— 语音 / 打字 / 主动说话 / 屏幕线索
  · 小智硬件客户端      ~/.laap/dialog/dialog.db     —— turns 表（session, device, user_text, bot_text, ts）
    路径可用环境变量 LAAP_DIALOG_DIR 改（和 laap_dialog_memory 同口径）。
"""
from __future__ import annotations

import os
import sqlite3
import time
from datetime import date as _date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import laap_dive_chatlog as CL


def _device_db() -> Path:
    base = Path(os.environ.get("LAAP_DIALOG_DIR") or (Path.home() / ".laap" / "dialog"))
    return base / "dialog.db"


def device_turns_between(t0: float, t1: float, limit: int = 400) -> List[Dict[str, Any]]:
    """读硬件客户端的对话库（只读打开，打不开就当没有——绝不因它坏了让日历打不开）。"""
    db = _device_db()
    if not db.exists():
        return []
    out: List[Dict[str, Any]] = []
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        con.row_factory = sqlite3.Row
        cur = con.execute(
            "SELECT id, session, device, user_text, bot_text, ts FROM turns WHERE ts >= ? AND ts < ? ORDER BY ts",
            (float(t0), float(t1)))
        for r in cur.fetchall():
            ts = float(r["ts"] or 0)
            dt = datetime.fromtimestamp(ts)
            who = r["device"] or r["session"] or ""
            u = str(r["user_text"] or "").strip()
            b = str(r["bot_text"] or "").strip()
            if u:
                out.append({"id": f"dev-{r['id']}-u", "ts": ts, "date": dt.strftime("%Y-%m-%d"),
                            "time": dt.strftime("%H:%M:%S"), "role": "user", "text": u[:600],
                            "source": "device", "session": str(who), "device": str(who)})
            if b:
                out.append({"id": f"dev-{r['id']}-a", "ts": ts + 0.001, "date": dt.strftime("%Y-%m-%d"),
                            "time": dt.strftime("%H:%M:%S"), "role": "aris", "text": b[:600],
                            "source": "device", "session": str(who), "device": str(who)})
        con.close()
    except Exception:  # noqa: BLE001
        return out
    return out[:limit]


def _gate_token() -> str:
    import os as _os
    t = _os.environ.get("LAAP_GATE_TOKEN") or ""
    if t:
        return t.strip()
    for p in _gate_token_paths():
        try:
            s = open(p, encoding="utf-8").read().strip()
            if s:
                return s
        except OSError:
            pass
    return ""


def _gate_token_paths():
    """记忆门钥匙候选：LAAP 本体 / ~/.laap（以前写死 D:\\LAAP，别的机器上没有）。"""
    out = []
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        roots = [_P.laap_root(), Path.home() / ".laap"]
    except Exception:  # noqa: BLE001
        roots = [Path.home() / ".laap"]
    for r in roots:
        for rel in (("state", "memory_gate", "gate.token"), ("memory_gate", "gate.token")):
            p = Path(r).joinpath(*rel)
            if p not in out:
                out.append(p)
    return out


def vault_turns_between(t0: float, t1: float, limit: int = 800) -> List[Dict[str, Any]]:
    """从 memory-gate 的 /byday 取旧账（LAAP vault 里的 conversation，按 UTC 区间）。

    为什么要它：chatlog 只有最近几天（12-20 才有），而 vault 里有 4 个多月的对话。
    日历要能往前翻——「上个月我们说过什么」不能是一片空白。
    拿不到（gate 不在 / 没 token / 超时）就返回空：日历不能因为记忆门挂了而打不开。
    """
    import json as _json
    import urllib.request
    from datetime import datetime as _dt, timezone as _tz

    tok = _gate_token()
    if not tok:
        return []
    body = {"start": _dt.fromtimestamp(t0, _tz.utc).isoformat(),
            "end": _dt.fromtimestamp(t1, _tz.utc).isoformat(), "limit": int(limit)}
    try:
        req = urllib.request.Request("http://127.0.0.1:11523/byday", data=_json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + tok})
        data = _json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    out: List[Dict[str, Any]] = []
    role_map = {"lorry": "user", "aris": "aris", "user": "user"}
    for it in (data.get("items") or []):
        ts_s = str(it.get("timestamp") or "")
        try:
            ts = _dt.fromisoformat(ts_s).timestamp()
        except Exception:  # noqa: BLE001
            continue
        role = role_map.get(str(it.get("role") or "").lower())
        text = str(it.get("content") or "").strip()
        if not role or not text:
            continue
        dt = _dt.fromtimestamp(ts)
        out.append({"id": f"vault-{it.get('id')}", "ts": ts, "date": dt.strftime("%Y-%m-%d"),
                    "time": dt.strftime("%H:%M:%S"), "role": role, "text": text[:600],
                    "source": "vault", "session": "vault"})
    return out


def _merge_vault(existing: List[Dict[str, Any]], extra: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """去重：vault 里同一句和 chatlog 里的是同一轮对话（语音那条还是写进 vault 的）。"""
    seen = {str(x.get("text") or "").strip()[:36] for x in existing}
    out = list(existing)
    for e in extra:
        key = str(e.get("text") or "").strip()[:36]
        if key and key not in seen:
            seen.add(key)
            out.append(e)
    return out


def _day_bounds(d: str) -> tuple[float, float]:
    y, m, dd = [int(x) for x in d.split("-")]
    t0 = datetime(y, m, dd).timestamp()
    return t0, t0 + 86400


def day(date_str: str) -> Dict[str, Any]:
    """那天的全部轮次（dive 账本 + 硬件客户端），按时间排。"""
    try:
        t0, t1 = _day_bounds(date_str)
    except Exception:  # noqa: BLE001
        return {"date": date_str, "count": 0, "items": [], "error": "日期格式要 YYYY-MM-DD"}
    items = [r for r in CL.day_list(date_str)]
    items += device_turns_between(t0, t1)
    items = _merge_vault(items, vault_turns_between(t0, t1, limit=400))
    items.sort(key=lambda r: float(r.get("ts") or 0))
    by_source: Dict[str, int] = {}
    for it in items:
        s = str(it.get("source") or "?")
        by_source[s] = by_source.get(s, 0) + 1
    return {"date": date_str, "count": len(items), "sources": by_source, "items": items}


def month(year: int, mon: int) -> Dict[str, Any]:
    """这个月哪些天有对话。"""
    prefix = f"{int(year):04d}-{int(mon):02d}-"
    first = datetime(int(year), int(mon), 1)
    nxt = datetime(int(year) + (1 if int(mon) == 12 else 0), 1 if int(mon) == 12 else int(mon) + 1, 1)
    days: Dict[str, Dict[str, Any]] = {}

    def _bump(d: str, source: str, user_text: str = "") -> None:
        e = days.setdefault(d, {"count": 0, "sources": {}, "preview": ""})
        e["count"] += 1
        e["sources"][source] = e["sources"].get(source, 0) + 1
        if not e["preview"] and user_text:
            e["preview"] = user_text[:60]

    # dive 账本（一次读全，按天归）
    for r in CL.load_all():
        d = str(r.get("date") or "")
        if d.startswith(prefix):
            _bump(d, str(r.get("source") or "?"), str(r.get("text") or "") if r.get("role") == "user" else "")
    # 硬件客户端（~/.laap/dialog/dialog.db）
    for it in device_turns_between(first.timestamp(), nxt.timestamp(), limit=2000):
        _bump(it["date"], "device", it["text"] if it["role"] == "user" else "")
    # LAAP vault 旧账（/byday）——聊天日历能往前翻
    for it in vault_turns_between(first.timestamp(), nxt.timestamp(), limit=3000):
        _bump(it["date"], "vault", it["text"] if it["role"] == "user" else "")
    return {"year": int(year), "month": int(mon), "days": days, "total_days": len(days),
            "total_items": sum(v["count"] for v in days.values())}


def stats() -> Dict[str, Any]:
    s = CL.stats()
    db = _device_db()
    dev = 0
    if db.exists():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
            dev = int(con.execute("SELECT COUNT(*) FROM turns").fetchone()[0] or 0)
            con.close()
        except Exception:  # noqa: BLE001
            dev = -1
    return {"chatlog": s, "device_db": str(db), "device_exists": db.exists(), "device_turns": dev,
            "now": time.time()}
