# -*- coding: utf-8 -*-
"""LAAP 桥 —— 把 LAAP（relay :8091 的 MCP 端口）接到 dive 里来。

## 为什么要有这一层

dive 自己有一张工具表（laap_dive_tools，50 来个：开应用、看屏幕、记忆、生图…）。
LAAP 那一头有 355 个工具 + 认知状态 + 记忆库 + 任务总线。以前这两张表互不相识：
dive 里问「LAAP 里有没有能深度递归的工具」，只能靠模型背答案。

这一层只做一件事：**用 MCP 协议（SSE）连上 relay，把它的三个门面摆到 dive 手边**

    laap_tool_search(query)   → 在 355 个工具里按意图检索
    laap_tool_call(name, args) → 调其中一个
    laap_recall / laap_remember / laap_before_turn / laap_cognitive_status

协议：GET /sse 拿一个 endpoint（/messages/?session_id=...），之后 JSON-RPC 2.0 走 POST。
零第三方依赖之外只用了 requests（dive 包里本来就有）。

对上层是「能用就用，不能用就当没有」：relay 挂掉/超时都返回 None，不抛异常——
悬浮球不能因为 LAAP 重启就哑了。
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from typing import Any, Dict, Optional

try:
    import requests
except Exception:  # pragma: no cover - requests 一定在，但别让 import 炸掉整个球
    requests = None  # type: ignore

DEFAULT_URL = os.environ.get("LAAP_RELAY_URL") or "http://127.0.0.1:8091"
CLIENT_NAME = "laap-dive"


class LaapBridge:
    def __init__(self, base: str = DEFAULT_URL, timeout: float = 20.0) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self._lock = threading.RLock()
        self._sess = None            # requests.Session（SSE 那条用）
        self._endpoint: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._alive = False
        self._pending: Dict[int, "queue.Queue[dict]"] = {}
        self._id = 0
        self._last_ok = 0.0

    # ── 连接 ────────────────────────────────────────────────
    def _connect(self) -> bool:
        if requests is None or self._alive:
            return self._alive
        try:
            self._sess = requests.Session()
            r = self._sess.get(self.base + "/sse", stream=True, timeout=(3, 60))
            if r.status_code != 200:
                return False
            self._stream = r
            self._q: "queue.Queue[tuple[str, str]]" = queue.Queue()
            self._alive = True
            self._thread = threading.Thread(target=self._reader, name="laap-sse", daemon=True)
            self._thread.start()
            # 等 endpoint 事件
            deadline = time.time() + 5.0
            while time.time() < deadline and not self._endpoint:
                time.sleep(0.02)
            if not self._endpoint:
                self._alive = False
                return False
            # 初始化握手
            res = self._rpc("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": "1.0"}}, timeout=8.0)
            if not res:
                self._alive = False
                return False
            self._notify("notifications/initialized")
            self._last_ok = time.time()
            return True
        except Exception:  # noqa: BLE001
            self._alive = False
            return False

    def _reader(self) -> None:
        """读 SSE 流：event: endpoint / data: <url> 或 data: <json-rpc>。"""
        ev = ""
        try:
            for raw in self._stream.iter_lines(decode_unicode=True):
                if not self._alive:
                    break
                if raw is None:
                    continue
                line = raw.rstrip("\r")
                if not line:
                    ev = ""
                    continue
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data = line[5:].strip()
                    if ev == "endpoint" or ("/messages" in data and not data.startswith("{")):
                        self._endpoint = data
                        continue
                    try:
                        msg = json.loads(data)
                    except Exception:  # noqa: BLE001
                        continue
                    mid = msg.get("id")
                    if mid is not None and mid in self._pending:
                        self._pending[mid].put(msg)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._alive = False
            self._endpoint = None
            # 把所有挂着的等待者叫醒（超时由它们自己判）
            for q in list(self._pending.values()):
                try:
                    q.put({"_closed": True})
                except Exception:  # noqa: BLE001
                    pass

    def _post(self, payload: dict, timeout: float = 8.0) -> bool:
        try:
            r = requests.post(self._endpoint, json=payload, timeout=timeout)
            return r.status_code in (200, 202)
        except Exception:  # noqa: BLE001
            self._alive = False
            return False

    def _notify(self, method: str, params: Optional[dict] = None) -> bool:
        if not self._endpoint:
            return False
        return self._post({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _rpc(self, method: str, params: dict, timeout: float = 20.0) -> Optional[dict]:
        with self._lock:
            if not self._endpoint:
                return None
            self._id += 1
            mid = self._id
            q: "queue.Queue[dict]" = queue.Queue()
            self._pending[mid] = q
            try:
                if not self._post({"jsonrpc": "2.0", "id": mid, "method": method, "params": params}):
                    return None
                try:
                    msg = q.get(timeout=timeout)
                except queue.Empty:
                    return None
                if msg.get("_closed"):
                    return None
                return msg
            finally:
                self._pending.pop(mid, None)

    def _call(self, method: str, params: dict, timeout: float = 20.0) -> Optional[dict]:
        """连不上/断了就重连一次；仍失败返回 None（不抛）。"""
        try:
            if not self._alive and not self._connect():
                return None
            res = self._rpc(method, params, timeout=timeout)
            if res is None:
                self._alive = False
                self._endpoint = None
                if not self._connect():
                    return None
                res = self._rpc(method, params, timeout=timeout)
            return res
        except Exception:  # noqa: BLE001
            return None

    # ── 对外 ────────────────────────────────────────────────
    @staticmethod
    def _text(res: Optional[dict]) -> str:
        if not res:
            return ""
        if "error" in res:
            return "[LAAP] 出错：" + str((res.get("error") or {}).get("message", res.get("error")))[:300]
        r = res.get("result") or {}
        if isinstance(r, dict):
            c = r.get("content")
            if isinstance(c, list) and c:
                return "\n".join(str(x.get("text") or "") for x in c if isinstance(x, dict)).strip()
            return json.dumps(r, ensure_ascii=False)[:4000]
        return str(r)[:4000]

    def tools(self) -> list:
        res = self._call("tools/list", {})
        return (((res or {}).get("result") or {}).get("tools") or [])

    def call_tool(self, name: str, arguments: Optional[dict] = None, timeout: float = 45.0) -> str:
        res = self._call("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        return self._text(res)

    def tool_search(self, query: str, top_k: int = 8) -> str:
        return self.call_tool("laap_tool_search", {"query": query, "top_k": int(top_k or 8)}, timeout=25)

    def tool_call(self, name: str, arguments: Optional[dict] = None) -> str:
        return self.call_tool("laap_tool_call", {"name": name, "arguments": arguments or {}}, timeout=60)

    def recall(self, query: str, limit: int = 6) -> str:
        return self.call_tool("laap_recall", {"query": query, "limit": int(limit or 6)}, timeout=25)

    def remember(self, content: str, importance: float = 0.6) -> str:
        return self.call_tool("laap_remember", {"content": content, "importance": float(importance)}, timeout=20)

    def before_turn(self, user_message: str = "", session_id: str = "laap-dive") -> str:
        return self.call_tool("laap_before_turn",
                              {"session_id": session_id, "user_message": user_message}, timeout=30)

    def after_turn(self, response: str, session_id: str = "laap-dive") -> str:
        return self.call_tool("laap_after_turn",
                              {"session_id": session_id, "response": response}, timeout=20)

    def cognitive_status(self, session_id: str = "laap-dive") -> str:
        return self.call_tool("laap_cognitive_status", {"session_id": session_id}, timeout=15)

    def health(self) -> dict:
        t0 = time.time()
        ts = self.tools()
        return {"ok": bool(ts), "tools": len(ts), "ms": int((time.time() - t0) * 1000), "base": self.base}


_BRIDGE: Optional[LaapBridge] = None
_BLOCK = threading.Lock()


def get_bridge() -> LaapBridge:
    global _BRIDGE
    if _BRIDGE is None:
        with _BLOCK:
            if _BRIDGE is None:
                _BRIDGE = LaapBridge()
    return _BRIDGE
