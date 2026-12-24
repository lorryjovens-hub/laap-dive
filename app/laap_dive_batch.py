# -*- coding: utf-8 -*-
"""异步多任务 / 并行工具调用（「一次同时做几件事」）。

设计：和慢脑共用一本账（_state/dive-tasks/<id>.json）——
    id: "pb-<毫秒时间戳>-<四位>"
    kind: "batch", status: running|done|partial|failed, items: [{name,args,status,output,ms}]
submit() 立刻返回（不等）；wait() 等一段时间看是不是全好了。
工具入口 run_parallel(calls=[...], wait_s=8)：8 秒内全做完就当场给结果，没做完把任务号给模型，
之后用 task_status(task_id=...) 查 —— 这就是「异步多任务」的手感。

安全：有副作用的动手工具（click/type/fast_steps/open_*/browser_*/run_command）不许并行
（同时点两下会打架、同时开两个浏览器会抢同一个 Playwright）；只在调用方是 "safe" 白名单时才并发。
"""
from __future__ import annotations

import concurrent.futures as _cf
import json
import os
import random
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
TASKS_DIR = Path(os.environ.get("LAAP_DIVE_TASKS") or (HERE / "_state" / "dive-tasks"))

_POOL = _cf.ThreadPoolExecutor(max_workers=8, thread_name_prefix="dive-batch")
_LOCK = threading.RLock()
_NOTIFY = None          # 网关挂进来的回调（线程里调用）
_RUNNING: Dict[str, Dict[str, Any]] = {}

# 并行安全白名单：只读 / 互不相干的
SAFE_TOOLS = {
    "web_search", "memory_recall", "screen_tokens", "screen_snapshot", "screen_annotate",
    "see_screen", "see_camera", "see_image", "browser_read", "browser_look",
    "task_status", "list_recipes", "laap_tool_search", "skill_route", "skill_read",
    "search_skills", "read_skill", "google_search", "web_fetch",
    "laap_recall", "laap_tool_call", "screen_check",
}
# 这几个只读但要走浏览器/进程，串行更稳
_SERIAL_EVEN_IF_SAFE = {"see_camera"}


def set_notifier(fn) -> None:
    global _NOTIFY
    _NOTIFY = fn


def _now() -> float:
    return time.time()


def _path(tid: str) -> Path:
    return TASKS_DIR / f"{tid}.json"


def _save(rec: Dict[str, Any]) -> None:
    try:
        TASKS_DIR.mkdir(parents=True, exist_ok=True)
        p = _path(rec["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass


def _emit(rec: Dict[str, Any]) -> None:
    if not _NOTIFY:
        return
    try:
        _NOTIFY({"type": "task", "id": rec["id"], "kind": "batch", "status": rec.get("status"),
                 "goal": rec.get("label") or "并行任务",
                 "summary": rec.get("summary") or ""})
    except Exception:  # noqa: BLE001
        pass


def _new_id() -> str:
    return "pb-%d-%04x" % (int(time.time() * 1000), random.randint(0, 0xFFFF))


def submit(calls: List[Dict[str, Any]], label: str = "", runner=None) -> Dict[str, Any]:
    """把一组工具调用丢进线程池并发跑，立刻返回台账记录（不等结果）。

    calls: [{"name": "web_search", "args": {"query": "..."}}, ...] 或 {"tool": ...}
    runner: 注入的执行函数（测试用），默认 laap_dive_tools.run_tool
    """
    calls = [c for c in (calls or []) if isinstance(c, dict)]
    rec: Dict[str, Any] = {"id": _new_id(), "kind": "batch", "label": str(label or "")[:80],
                           "status": "running", "started": _now(), "finished": None,
                           "items": [{"name": str(c.get("name") or c.get("tool") or ""),
                                      "args": c.get("args") if isinstance(c.get("args"), dict) else {},
                                      "status": "queued", "output": "", "ms": 0}
                                     for c in calls]}
    if not rec["items"]:
        rec["status"], rec["summary"] = "failed", "没有要做的调用"
        return rec
    _save(rec)
    with _LOCK:
        _RUNNING[rec["id"]] = rec

    def _one(i: int) -> None:
        it = rec["items"][i]
        t0 = time.time()
        it["status"] = "running"
        try:
            if runner is not None:
                out = runner(it["name"], it["args"])
            else:
                import laap_dive_tools as DT  # noqa: PLC0415
                out = DT.run_tool(it["name"], it["args"])
            it["output"] = str(out or "")[:1500]
            it["status"] = "done"
        except Exception as exc:  # noqa: BLE001
            it["status"] = "failed"
            it["output"] = f"{type(exc).__name__}: {exc}"
        it["ms"] = int((time.time() - t0) * 1000)

    futs = [_POOL.submit(_one, i) for i in range(len(rec["items"]))]

    def _join() -> None:
        for f in futs:
            try:
                f.result(timeout=120)
            except Exception:  # noqa: BLE001
                pass
        with _LOCK:
            done = sum(1 for x in rec["items"] if x["status"] == "done")
            bad = sum(1 for x in rec["items"] if x["status"] == "failed")
            rec["finished"] = _now()
            rec["status"] = "done" if bad == 0 else ("failed" if done == 0 else "partial")
            rec["summary"] = f"{len(rec['items'])} 件：成 {done} / 败 {bad}"
            _save(rec)
            _emit(rec)

    threading.Thread(target=_join, daemon=True, name="dive-batch-join").start()
    return rec


def get(tid: str) -> Optional[Dict[str, Any]]:
    tid = str(tid or "").strip()
    if not tid:
        return None
    with _LOCK:
        r = _RUNNING.get(tid)
        if r is not None:
            return json.loads(json.dumps(r, ensure_ascii=False))
    p = _path(tid)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
    return None


def recent(n: int = 5) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        files = sorted(TASKS_DIR.glob("pb-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    except OSError:
        files = []
    for f in files:
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    return out


def wait(tid: str, timeout_s: float = 8.0) -> Dict[str, Any]:
    """等这个批次做完（最多 timeout_s 秒）；到点没完就返回当前快照。"""
    deadline = time.time() + max(0.0, float(timeout_s))
    rec = get(tid) or {}
    while rec.get("status") == "running" and time.time() < deadline:
        time.sleep(0.15)
        rec = get(tid) or rec
    return rec


def validate(calls: List[Dict[str, Any]]) -> str:
    """检查这组调用能不能并行；能 → 空串，不能 → 原因。"""
    for c in (calls or []):
        if not isinstance(c, dict):
            return "calls 里有一项不是对象。"
        nm = str(c.get("name") or c.get("tool") or "")
        if not nm:
            return "有调用没写 name。"
        if nm not in SAFE_TOOLS:
            return (f"「{nm}」是会动手/需要独占的工具，不能并行（同时点两下会打架、两个浏览器会抢同一个实例）。"
                    "要连做就用 fast_steps 一次做完；要各自独立地做就用 delegate_task。")
    return ""
