# -*- coding: utf-8 -*-
"""dive → LAAP 神经底板（nerve）接线。

## 为什么直接写 SQLite 而不 import nerve

nerve 的承诺是「无端口、无守护进程、SQLite WAL 共享，任何进程 import 即接入」。
dive 分发包里不带 laap-nerve（它属于 D:\\LAAP 本体的器官），但**底板是一张表**：
只要板子在那儿（D:\\LAAP\\laap-nerve\\board.db），按同样的两行 SQL 写就是同一个协议。
表结构对不上/文件不在 → 静默跳过（器官功能优先于观测，这是 nerve 接入协议的硬约束）。

写入的东西：
  slots:  organ.dive → {running, mode, clients, spoke_count, ...}
  events: dive.say / dive.tool / dive.spoke / dive.boot
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

def _default_dir() -> Path:
    """底板目录：LAAP 本体里那份（以前写死 D:\\LAAP\\laap-nerve）。"""
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        return _P.laap_root() / "laap-nerve"
    except Exception:  # noqa: BLE001
        return Path.home() / ".laap" / "laap-nerve"


def _db() -> Path | None:
    d = Path(os.environ.get("LAAP_NERVE_DATA_DIR") or _default_dir())
    p = d / "board.db"
    return p if p.exists() else None


def _conn() -> sqlite3.Connection | None:
    p = _db()
    if p is None:
        return None
    try:
        c = sqlite3.connect(str(p), timeout=5, isolation_level=None)
        c.execute("PRAGMA busy_timeout=3000")
        return c
    except Exception:  # noqa: BLE001
        return None


def report(fields: dict, ttl: float = 900) -> bool:
    """器官自报状态（organ.dive）。"""
    c = _conn()
    if c is None:
        return False
    try:
        payload = dict(fields)
        payload["_source"] = "dive"
        c.execute(
            "INSERT INTO slots(name, payload, updated_at, ttl) VALUES(?,?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload, "
            "updated_at=excluded.updated_at, ttl=excluded.ttl",
            ("organ.dive", json.dumps(payload, ensure_ascii=False), time.time(), ttl))
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


def event(topic: str, **payload: Any) -> int:
    """发事件（dive.say / dive.tool / dive.spoke）。返回 1=写入，0=不可用。"""
    c = _conn()
    if c is None:
        return 0
    try:
        c.execute("INSERT INTO events(ts, topic, source, payload) VALUES(?,?,?,?)",
                  (time.time(), str(topic), "dive", json.dumps(payload, ensure_ascii=False)))
        return 1
    except Exception:  # noqa: BLE001
        return 0
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
