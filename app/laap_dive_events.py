# -*- coding: utf-8 -*-
"""进程内事件总线（控制口/研究模块 → 网关 WS 广播）。

为什么需要它：控制口（8815）、研究引擎、舞台窗口都在网关同一个进程里跑；
而「推一条东西到聊天框」要发到网关的 websocket 客户端。以前只有一个
_on_task_event 专门推慢脑任务，别的东西（研究成稿、上屏回执）没路可走。

用法（发布方只管 push）：
    import laap_dive_events as EV
    EV.push({"type": "research_done", "id": "...", ...})

网关启动时注册投递函数：
    EV.set_pusher(_on_push)   # 由 it 把自己持有的 CLIENTS 转成一次广播
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

_PUSHER: Optional[Callable[[dict], None]] = None
_LOCK = threading.Lock()
_RECENT: list = []


def set_pusher(fn: Optional[Callable[[dict], None]]) -> None:
    global _PUSHER
    with _LOCK:
        _PUSHER = fn


def push(obj: Dict[str, Any]) -> bool:
    """推一条 JSON 消息给所有在线客户端。没人订阅返回 False（不抛）。"""
    if not isinstance(obj, dict):
        return False
    with _LOCK:
        fn = _PUSHER
        if len(_RECENT) < 50:
            _RECENT.append(obj)
    if fn is None:
        return False
    try:
        fn(obj)
        return True
    except Exception:  # noqa: BLE001
        return False


def recent(n: int = 10) -> list:
    with _LOCK:
        return list(_RECENT[-n:])
