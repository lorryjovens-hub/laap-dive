# -*- coding: utf-8 -*-
"""LAAP-dive 慢脑（System 2）：几十秒到几分钟的活，交出去立刻回话，做完再报。

为什么要有它
────────────
快脑（Seeduplex 实时 FC）只干几十到几百毫秒的事：搜一下、开个 App、点一下、记一条。
一旦事情超过这个量级（写代码、做工具、拆多步、要验收），硬让快脑去做就只有两种下场：
  · 同步等 → 语音通道每 20ms 在流，卡 30 秒对面以为死了；
  · 不等 → 模型只能编一句「我已经做了」，那是幻觉。

所以慢脑是一条真正异步的路：
  1. **任务台账**（`_state/dive-tasks/<id>.json`）：status / started / finished / summary / result。
     落盘 → 断线、重启、换界面（悬浮球 ↔ 硬件客户端）都查得到。
  2. **工人进程**（`laap_dive_worker.py`）：一件活一个子进程。可硬超时、可杀、不占语音线程。
  3. **独立验收**：工人写完不算完 —— 文件在不在 / 能不能跑 / 退出码（devagent 那一套）。
     验收不过就标 failed，不许说成 done。
  4. **幂等**：同一个 goal 正在跑时不再派第二个；刚完成 60 秒内重复同一句直接复用。

对外（网关用）：
    brain = SlowBrain(on_event=cb)      # cb(event: dict) 在后台线程里被调用
    brain.start()
    rec = brain.submit(kind, goal)       # kind ∈ {"code", "agent"}
    brain.list(limit=5) / brain.get(id) / brain.cancel(id)
事件：
    {"type":"task","id":..,"kind":..,"status":"queued|running|done|failed|timeout","goal":..,"summary":..}
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

HERE = Path(__file__).resolve().parent
TASKS_DIR = Path(os.environ.get("LAAP_DIVE_TASKS") or (HERE / "_state" / "dive-tasks"))
WORK_DIR = Path(os.environ.get("LAAP_DIVE_WORK") or (HERE / "_state" / "dive-workspace"))
WORKER = HERE / "laap_dive_worker.py"

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
TIMEOUT: Dict[str, float] = {"code": 600.0, "agent": 600.0, "browser": 420.0, "pi": 900.0, "hana": 300.0}
DONE_REUSE_S = 60.0  # 刚做完的同 goal 复用窗口（防止一句话被说两遍就派两次）


def _python() -> str:
    """工人用哪个解释器：显式指定（LAAP_DIVE_PYTHON，安装包用自带的）> LAAP 本体上的 .venv > 当前解释器。"""
    env = (os.environ.get("LAAP_DIVE_PYTHON") or "").strip()
    if env and Path(env).exists():
        return env
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        cand = _P.laap_root() / ".venv" / "Scripts" / "python.exe"
        if cand.exists():
            return str(cand)
    except Exception:  # noqa: BLE001
        pass
    return sys.executable


def _log(tag: str, msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] [brain:{tag}] {msg}"
    try:
        with open(HERE / "_scratch" / "laap-dive-brain.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def _now() -> float:
    return time.time()


class SlowBrain:
    """慢脑的任务池（线程安全）。一件活 = 一个子进程 + 一个 json 文件。"""

    def __init__(self, on_event: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self._on_event = on_event
        self._lock = threading.RLock()
        self._procs: Dict[str, subprocess.Popen] = {}
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        TASKS_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        self._load_recent()

    # ── 落盘 ────────────────────────────────────────────────
    def _path(self, tid: str) -> Path:
        return TASKS_DIR / f"{tid}.json"

    def _save(self, rec: Dict[str, Any]) -> None:
        try:
            p = self._path(rec["id"])
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as exc:  # noqa: BLE001
            _log("save", f"{rec.get('id')} 落盘失败 {type(exc).__name__}: {exc}")

    def _load_recent(self) -> None:
        try:
            files = sorted(TASKS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:40]
        except OSError:
            return
        for f in files:
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(rec, dict) and rec.get("id"):
                    self._tasks[rec["id"]] = rec
            except Exception:  # noqa: BLE001
                continue
        # 上次进程死了还挂在 running 的：标成 interrupted（不许假装还在跑）
        for rec in self._tasks.values():
            if rec.get("status") in ("queued", "running"):
                rec["status"] = "interrupted"
                rec["finished"] = rec.get("finished") or _now()
                rec["summary"] = "上次网关重启时还没做完（工人进程已不在）。要接着做就说一声。"
                self._save(rec)

    # ── 事件 ────────────────────────────────────────────────
    def _emit(self, rec: Dict[str, Any]) -> None:
        if not self._on_event:
            return
        try:
            self._on_event({
                "type": "task",
                "id": rec.get("id"),
                "kind": rec.get("kind"),
                "status": rec.get("status"),
                "goal": rec.get("goal"),
                "summary": rec.get("summary") or "",
                "started": rec.get("started"),
                "finished": rec.get("finished"),
            })
        except Exception as exc:  # noqa: BLE001
            _log("emit", f"{type(exc).__name__}: {exc}")

    # ── 查询 ────────────────────────────────────────────────
    def get(self, tid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._tasks.get(tid)
            return dict(rec) if rec else None

    def list(self, limit: int = 5) -> List[Dict[str, Any]]:
        with self._lock:
            rows = sorted(self._tasks.values(), key=lambda r: r.get("started") or 0, reverse=True)
            return [dict(r) for r in rows[: max(1, int(limit or 5))]]

    # ── 派活 ────────────────────────────────────────────────
    def _find_dup(self, kind: str, goal: str) -> Optional[Dict[str, Any]]:
        g = goal.strip()
        for rec in self._tasks.values():
            if rec.get("goal", "").strip() != g:
                continue
            st = rec.get("status")
            if st in ("queued", "running"):
                return rec
            if st == "done" and (rec.get("finished") or 0) > _now() - DONE_REUSE_S:
                return rec
        return None

    def submit(self, kind: str, goal: str, title: str = "", context: str = "", meta: Dict[str, Any] | None = None) -> Dict[str, Any]:
        """派一件慢活。立刻返回记录（status=queued/running），不等待。"""
        goal = str(goal or "").strip()
        k = str(kind or "").lower()
        if k in ("code", "agent", "browser", "pi", "hana"):
            kind = k
        else:
            kind = "code" if k in ("code", "coding", "编程") else "agent"
        if not goal:
            return {"error": "goal 为空"}
        with self._lock:
            dup = self._find_dup(kind, goal)
            if dup is not None:
                dup = dict(dup)
                dup["dup"] = True
                return dup
            tid = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
            rec: Dict[str, Any] = {
                "id": tid, "kind": kind, "goal": goal[:2000], "title": title[:80] or goal[:40],
                "status": "queued", "created": _now(), "started": _now(), "finished": 0.0,
                "summary": "", "error": "", "result": {},
            }
            if meta:
                rec["meta"] = dict(meta)          # 例如 {"tool": "名字"} → 做完自动装成工具
            self._tasks[tid] = rec
            self._save(rec)
            threading.Thread(target=self._spawn, args=(tid, context), daemon=True,
                             name=f"slowbrain-{tid}").start()
        self._emit(rec)
        return dict(rec)

    def _spawn(self, tid: str, context: str) -> None:
        rec = self._tasks[tid]
        out = TASKS_DIR / f"{tid}.result.json"
        cmd = [_python(), str(WORKER), "--id", tid, "--out", str(out)]
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["LAAP_DIVE_WORK"] = str(WORK_DIR)
        logf = open(TASKS_DIR / f"{tid}.log", "a", encoding="utf-8")
        try:
            proc = subprocess.Popen(cmd, cwd=str(HERE), stdout=logf, stderr=logf,
                                    creationflags=NO_WINDOW, env=env)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                rec.update({"status": "failed", "finished": _now(),
                            "summary": f"派不出去（{type(exc).__name__}: {exc}）"})
                self._save(rec)
            self._emit(rec)
            return
        with self._lock:
            self._procs[tid] = proc
            rec.update({"status": "running", "pid": proc.pid})
            self._save(rec)
        self._emit(rec)
        deadline = time.time() + TIMEOUT.get(rec.get("kind", "code"), 600.0)
        while proc.poll() is None and time.time() < deadline and not self._stop.is_set():
            time.sleep(0.4)
        if proc.poll() is None:  # 超时：硬杀
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                rec.update({"status": "timeout", "finished": _now(),
                            "summary": "做了太久（超过 %d 秒）被我掐了。可以说一声让我换个做法。" % int(TIMEOUT.get(rec.get("kind", "code"), 600.0))})
                self._save(rec)
            self._emit(rec)
            return
        # 工人正常退出：它自己会把结论写进 task 文件（status=done/failed），先读它
        disk: Dict[str, Any] = {}
        try:
            disk = json.loads(self._path(tid).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            disk = {}
        res: Dict[str, Any] = {}
        try:
            if out.exists():
                res = json.loads(out.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            res = {}
        with self._lock:
            if rec.get("status") not in ("done", "failed", "timeout"):
                st = str(disk.get("status") or "")
                ok = st == "done" if st in ("done", "failed") else bool(res.get("ok"))
                rec.update({
                    "status": (st if st in ("done", "failed") else ("done" if ok else "failed")),
                    "finished": disk.get("finished") or _now(),
                    "summary": str(disk.get("summary") or res.get("summary") or ("做完了。" if ok else "没做成。"))[:600],
                    "error": str(disk.get("error") or res.get("error") or "")[:400],
                    "result": disk.get("result") if isinstance(disk.get("result"), dict) else {k: v for k, v in res.items() if k not in ("summary", "ok")},
                })
                # 工具工坊（2026-12-22）：造工具的任务做完 → 自动激活（building → active）
                tool = str((rec.get("meta") or {}).get("tool") or "")
                if tool:
                    try:
                        import laap_dive_usertools as _UT  # noqa: PLC0415
                        note = _UT.on_task_done(tool, bool(rec.get("status") == "done"), str(rec.get("summary") or ""))
                        if note:
                            rec["summary"] = (str(rec.get("summary") or "") + " " + note).strip()[:600]
                    except Exception as exc:  # noqa: BLE001
                        _log("tool", f"on_task_done 失败：{type(exc).__name__}: {exc}")
                self._save(rec)
            self._procs.pop(tid, None)
        self._emit(rec)

    def mark(self, tid: str, **fields: Any) -> Optional[Dict[str, Any]]:
        """工人自己回写进度/结论时用（同一个 task 文件）。"""
        with self._lock:
            rec = self._tasks.get(tid)
            if not rec:
                return None
            rec.update(fields)
            self._save(rec)
        return dict(rec)

    def cancel(self, tid: str) -> bool:
        with self._lock:
            proc = self._procs.get(tid)
            rec = self._tasks.get(tid)
        if not rec:
            return False
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            rec.update({"status": "cancelled", "finished": _now(), "summary": "取消了。"})
            self._save(rec)
        self._emit(rec)
        return True

    # ── 后台看护（可选） ────────────────────────────────────
    def start(self) -> None:
        return None

    def stop(self) -> None:
        self._stop.set()


# ───────────────────────── 纯文本汇总（给语音模型念） ─────────────────────────

def short_summary(rec: Dict[str, Any]) -> str:
    """把任务记录压成一句能念出来的话。"""
    st = rec.get("status")
    if st == "done":
        s = str(rec.get("summary") or "").strip()
        return s or "做完了。"
    if st == "failed":
        return "没做成：" + (str(rec.get("summary") or rec.get("error") or "").strip() or "不知道哪里卡住了")[:200]
    if st in ("running", "queued"):
        return "还在做。"
    if st == "timeout":
        return str(rec.get("summary") or "做得太久，掐了。")
    if st == "interrupted":
        return str(rec.get("summary") or "上次没做完。")
    return str(rec.get("summary") or st or "")


if __name__ == "__main__":  # 手测：python laap_dive_brain.py "写个 hello.py ..."
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("goal", nargs="?")
    ap.add_argument("--kind", default="code")
    a = ap.parse_args()
    if not a.goal:
        print("用法: laap_dive_brain.py <goal> [--kind code|agent]")
        raise SystemExit(2)
    b = SlowBrain(on_event=lambda e: print("EVENT", json.dumps(e, ensure_ascii=False)[:300]))
    r = b.submit(a.kind, a.goal)
    print("submitted", r.get("id"))
    while True:
        rec = b.get(r["id"]) or {}
        if rec.get("status") not in ("queued", "running"):
            print(json.dumps({k: rec.get(k) for k in ("status", "summary", "error")}, ensure_ascii=False))
            break
        time.sleep(1)
