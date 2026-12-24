#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""laap_dive_code 契约：PI RPC 事件 → 任务的文本/工具/首句延迟/收尾，全程离线（不启子进程）。

模拟的就是 docs/rpc.md 里那几种事件：message_update(text_delta)、tool_execution_start/end、
agent_settled、auto_retry_start、response(success=false)。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import laap_dive_code as C  # noqa: E402


def _ev(job, kind, payload):
    job["events"].append((kind, payload))


def main() -> int:
    eng = C.CodeEngine()
    hooks: list = []
    C.set_hook(lambda e: hooks.append(e))
    C.add_listener(lambda jid, kind, payload: _ev(eng.jobs.get(jid) or {"events": []}, kind, payload))

    # 手工塞一条 running 任务（不走 submit → 不启子进程）
    job = {"id": "code-t1", "prompt": "写个 hello.py", "state": "running", "text": "", "tools": [],
           "error": "", "retries": 0, "steers": [], "t0": time.time(), "first_delta_s": None,
           "done_s": None, "events": []}
    eng.jobs["code-t1"] = job
    eng.order.append("code-t1")
    eng.cur = "code-t1"

    # 1) 流式文本
    for chunk in ("好，", "我先写", " hello.py"):
        eng._on_event({"type": "message_update",
                       "assistantMessageEvent": {"type": "text_delta", "delta": chunk}})
    assert job["text"] == "好，我先写 hello.py", job["text"]
    assert job["first_delta_s"] is not None and job["first_delta_s"] >= 0
    assert [k for k, _ in job["events"]] == ["delta", "delta", "delta"]

    # 2) 工具起止
    eng._on_event({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "write",
                   "args": {"path": "hello.py"}})
    assert len(job["tools"]) == 1 and job["tools"][0]["ok"] is None
    eng._on_event({"type": "tool_execution_end", "toolCallId": "c1", "toolName": "write", "isError": False,
                   "result": {"content": [{"type": "text", "text": "wrote hello.py"}]}})
    assert job["tools"][0]["ok"] is True and "wrote" in job["tools"][0]["out"]
    assert job["tools"][0].get("ms") is not None

    # 3) 轻量重试（连接抖动）只记数、不结束
    eng._on_event({"type": "auto_retry_start", "attempt": 1, "errorMessage": "Connection error."})
    assert job["retries"] == 1 and job["state"] == "running"

    # 4) agent_settled → 收尾 + 钩子 + 摘要
    eng._on_event({"type": "agent_settled"})
    assert job["state"] == "done", job["state"]
    assert job["done_s"] is not None and eng.cur is None
    assert hooks and hooks[-1]["kind"] == "code" and hooks[-1]["status"] == "done", hooks
    assert "hello.py" in eng.summary(job) or "写" in eng.summary(job)
    snap = eng.snapshot("code-t1")
    assert snap["tools"] == [{"name": "write", "ok": True, "ms": job["tools"][0]["ms"]}], snap

    # 5) prompt 被拒（success=false）→ failed
    job2 = {"id": "code-t2", "prompt": "x", "state": "running", "text": "", "tools": [], "error": "",
            "retries": 0, "steers": [], "t0": time.time(), "first_delta_s": None, "done_s": None, "events": []}
    eng.jobs["code-t2"] = job2
    eng.cur = "code-t2"
    eng._on_event({"type": "response", "id": "code-t2", "command": "prompt", "success": False, "error": "busy"})
    assert job2["state"] == "failed" and "busy" in job2["error"], job2

    # 6) 空回复也判 failed（不假装写成）
    job3 = {"id": "code-t3", "prompt": "x", "state": "running", "text": "  ", "tools": [], "error": "",
            "retries": 0, "steers": [], "t0": time.time(), "first_delta_s": None, "done_s": None, "events": []}
    eng.jobs["code-t3"] = job3
    eng.cur = "code-t3"
    eng._on_event({"type": "agent_settled"})
    assert job3["state"] == "failed", job3

    # 7) 默认工作目录落在 state 下
    d = C.work_dir({"work_dir": ""})
    assert d.name == "dive-code", d

    # 8) 子进程环境剥掉了死代理
    env = C._child_env()
    assert not any(k in env for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "WSS_PROXY", "http_proxy")), env
    assert env.get("NO_PROXY") == "*"

    print("PASS laap_dive_code（流式文本 / 工具起止 / 重试 / 收尾钩子 / 拒绝 / 空回复 / 工作目录 / 剥代理）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
