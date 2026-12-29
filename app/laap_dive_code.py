# -*- coding: utf-8 -*-
"""LAAP-dive 代码引擎 —— 把 PI 的 RPC 会话挂在进程里：说一句就开写，边写边流，能改口能停。

和「delegate_task(kind='code' / 'pi')」的分工：

    delegate_task   → 后台慢脑：`pi -p` 一次性跑完才回话，中间看不见、改不了、停不了
    CodeEngine（本文件）→ 常驻一条 `pi --mode rpc` 会话（JSONL over stdio）：
                          · 流式吐字（text_delta），第一句出来就报给 lorry
                          · 中途 steer 改方向、abort 立刻停
                          · 同一个进程复用 —— 第二次起不用再等冷启动
                          · 工具执行（write / edit / bash / read）逐条上报

PI 的 TypeScript SDK 只有 Node 能 import；对 Python 侧，官方文档给的就是 RPC 模式
（docs/rpc.md：「For non-Node.js integrations, use RPC mode over stdin/stdout」）。
这里就是那个 RPC 客户端的 Python 实现。

环境变量：
    LAAP_PI_CLI        PI 的 cli.js 或 pi.exe 路径（不给就自动找 npm 全局安装 / 本机 pi.exe）
    LAAP_CODE_MODEL    provider/model 覆盖，如 deepseek/deepseek-flash
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

HERE = Path(__file__).resolve().parent

_MUTED_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "WS_PROXY", "WSS_PROXY",
                   "http_proxy", "https_proxy", "all_proxy", "ws_proxy", "wss_proxy")

MAX_JOBS = 12          # 只留最近这么多条在内存里
MAX_JOB_S = 600.0      # 一条活最长 10 分钟，超了 abort
IDLE_SHUTDOWN_S = 900.0  # 空闲 15 分钟把子进程收了（省内存），下次再起

_lock = threading.RLock()
_ENGINE: Optional["CodeEngine"] = None
_HOOK: Optional[Callable[[dict], None]] = None
_LISTENERS: List[Callable[[str, str, dict], None]] = []


# ─────────────────────────── 路径 / 配置 ───────────────────────────

def _settings() -> dict:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return S.load() or {}
    except Exception:  # noqa: BLE001
        return {}


def _code_cfg() -> dict:
    d = _settings()
    cfg = dict(d.get("code") or {})
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "provider": str(cfg.get("provider") or os.environ.get("LAAP_CODE_PROVIDER") or "deepseek"),
        "model": str(cfg.get("model") or os.environ.get("LAAP_CODE_MODEL") or "deepseek-flash"),
        "api_key": str(cfg.get("api_key") or ""),
        "thinking": str(cfg.get("thinking") or "low"),
        "work_dir": str(cfg.get("work_dir") or ""),
        "context_files": bool(cfg.get("context_files", False)),
    }


def _state_dir() -> Path:
    env = os.environ.get("LAAP_DIVE_STATE_DIR", "").strip()
    if env:
        return Path(env)
    try:
        import laap_dive_paths as P  # noqa: PLC0415
        return P.state_dir()
    except Exception:  # noqa: BLE001
        return Path.home() / ".laap" / "dive"


def work_dir(cfg: Optional[dict] = None) -> Path:
    """代码引擎的默认工作目录：<state>/dive-code（没有就建）。"""
    cfg = cfg or _code_cfg()
    d = Path(cfg.get("work_dir") or (_state_dir() / "dive-code"))
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def _find_cli() -> str:
    """PI 的入口：env → npm 全局 cli.js → 本机 pi.exe。"""
    env = (os.environ.get("LAAP_PI_CLI") or "").strip()
    if env and Path(env).exists():
        return env
    cands = [
        Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "cli.js",
        Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "cli.js",
        Path("C:/Users/user/AppData/Roaming/npm/node_modules/@earendil-works/pi-coding-agent/dist/cli.js"),
    ]
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        cands.append(_P.laap_root() / "pi" / "pi-windows-x64" / "pi.exe")
    except Exception:  # noqa: BLE001
        pass
    for c in cands:
        try:
            if c.exists():
                return str(c)
        except OSError:
            continue
    return ""


def _pi_cmd() -> List[str]:
    cli = _find_cli()
    if not cli:
        return []
    if cli.lower().endswith(".js"):
        return ["node", cli]
    return [cli]


def _laap_llm_keys() -> Path:
    """LAAP 本体的钥匙箱（没装 LAAP 本体的机器上不存在——调用方会看 exists）。"""
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        return _P.laap_root() / "_state" / "llm_keys.json"
    except Exception:  # noqa: BLE001
        return Path.home() / ".laap" / "llm_keys.json"


def _api_key(cfg: dict) -> str:
    """key 的优先序：设置页填的 → llm_keys.json（LAAP 的钥匙箱）→ 环境变量 → 视觉 key 兜底。

    环境变量放后面是有血的教训：本机 shell 里有一条过期的 DEEPSEEK_API_KEY（…c276），
    pi 拿它一调就 401；而 llm_keys.json / 设置里那两把是好的。
    """
    if cfg.get("api_key"):
        return cfg["api_key"]
    for p in (_laap_llm_keys(), _state_dir() / "llm_keys.json"):
        try:
            k = json.loads(p.read_text("utf-8")).get("DEEPSEEK_API_KEY")
            if k:
                return str(k).strip()
        except Exception:  # noqa: BLE001
            continue
    env = os.environ.get("LAAP_CODE_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ""
    if env:
        return env.strip()
    # 设置页里那份视觉 key 就是 deepseek 的（同一个 provider）—— 兜底复用它
    try:
        vk = str((_settings().get("vision") or {}).get("api_key") or "")
        if vk and "deepseek" in str((_settings().get("vision") or {}).get("base") or ""):
            return vk
    except Exception:  # noqa: BLE001
        pass
    return ""


def _child_env() -> dict:
    """子进程环境：**剥掉代理**（本机 HTTP_PROXY 指向一个死代理 127.0.0.1:17898，
    node 的 fetch 会跟着走 → 模型一调就 Connection error）。"""
    e = {k: v for k, v in os.environ.items() if k not in _MUTED_ENV_KEYS}
    e["NO_PROXY"] = "*"
    e["no_proxy"] = "*"
    e["PYTHONUTF8"] = "1"
    return e


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


# ─────────────────────────── 钩子 ───────────────────────────

def set_hook(fn: Optional[Callable[[dict], None]]) -> None:
    """完成事件钩子（网关用 _on_task_event 把它推给客户端并念出来）。"""
    global _HOOK
    _HOOK = fn


def add_listener(fn: Callable[[str, str, dict], None]) -> None:
    """流式监听：fn(job_id, kind, payload)，kind ∈ delta / tool / state / done。"""
    if fn not in _LISTENERS:
        _LISTENERS.append(fn)


def _emit_listeners(jid: str, kind: str, payload: dict) -> None:
    for fn in list(_LISTENERS):
        try:
            fn(jid, kind, payload)
        except Exception:  # noqa: BLE001
            pass


# ─────────────────────────── 引擎 ───────────────────────────

class ReceiptStore:
    """Local, owner-scoped status journal. Never store prompts, output or tool args."""

    def __init__(self, path: Path, owner: str) -> None:
        self.path = path
        self.owner = owner

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=3)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("""CREATE TABLE IF NOT EXISTS code_receipts (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL,
                updated_at REAL NOT NULL, payload TEXT NOT NULL)""")
            con.commit()
        except Exception:
            con.close()
            raise
        return con

    @staticmethod
    def _payload(job: dict) -> str:
        tools = job.get("tools") or []
        return json.dumps({
            "id": job["id"], "state": job["state"], "t0": job["t0"],
            "first_delta_s": job.get("first_delta_s"), "done_s": job.get("done_s"),
            "tool_count": len(tools),
            "tool_succeeded": sum(t.get("ok") is True for t in tools),
            "tool_failed": sum(t.get("ok") is False for t in tools),
            "verified": False,
        }, ensure_ascii=False, allow_nan=False)

    def create(self, job: dict) -> bool:
        try:
            with closing(self._open()) as con, con:
                con.execute("INSERT INTO code_receipts VALUES (?,?,?,?,?)",
                            (job["id"], self.owner, job["state"], time.time(), self._payload(job)))
            return True
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return False

    def update(self, job: dict) -> bool:
        try:
            with closing(self._open()) as con, con:
                cur = con.execute(
                    "UPDATE code_receipts SET state=?, updated_at=?, payload=? WHERE id=? AND owner=?",
                    (job["state"], time.time(), self._payload(job), job["id"], self.owner))
                return cur.rowcount == 1
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return False

    def get(self, jid: str) -> dict:
        # Read existing journal only; a read must not create a new task or launch PI.
        if not self.path.is_file():
            return {}
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=3)) as con:
                row = con.execute("SELECT state,payload FROM code_receipts WHERE id=?", (jid,)).fetchone()
            if not row:
                return {}
            data = json.loads(row[1])
            if not isinstance(data, dict) or data.get("id") != jid:
                return {}
            data["state"] = row[0]
            if row[0] in ("running", "cancelling"):
                # Other/previous process may have acted; cannot own, resume or
                # pronounce its outcome from a stale receipt.
                data["state"] = "unconfirmed"
                data["prior_state"] = row[0]
            data["receipt_persisted"] = True
            return data
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return {}


class CodeEngine:
    """常驻 PI RPC 会话。一个进程、一条会话，流式、可 steer、可 abort。"""

    def __init__(self, journal_path: Path | None = None) -> None:
        self.receipts = ReceiptStore(journal_path or (_state_dir() / "code-receipts.sqlite3"), uuid.uuid4().hex)
        self.proc: Optional[subprocess.Popen] = None
        self.jobs: Dict[str, dict] = {}
        self.order: List[str] = []
        self.cur: Optional[str] = None        # 正在跑的 job id
        self.started_at = 0.0
        self.last_used = 0.0
        self.stderr_tail = ""
        self.ready = False
        self._accepting = True
        self._counter = 0

    # ── 进程生命周期 ──
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> str:
        with _lock:
            return self._start_locked()

    def _start_locked(self) -> str:
        if self.alive():
            return "已有"
        if self.proc is not None:
            self._fail_all_running("PI 旧进程退出，结果未核验")
        cfg = _code_cfg()
        if not cfg["enabled"]:
            return "代码引擎被关了（请 lorry 在设置里打开 code.enabled）"
        cmd = _pi_cmd()
        if not cmd:
            return "找不到 PI CLI（设 LAAP_PI_CLI，或 npm i -g @earendil-works/pi-coding-agent）"
        key = _api_key(cfg)
        args = list(cmd) + ["--mode", "rpc", "--no-session", "--no-extensions", "--no-skills",
                            "--provider", cfg["provider"], "--model", cfg["model"]]
        # 不读 AGENTS.md / CLAUDE.md（家里那份是 pi 会话的「记忆唤醒协议」，代码引擎不需要，
        # 而且它会让模型去跑 /mnt/d/laap 的脚本、白白浪费一拍）。真要在某个仓库里干活时再打它。
        if not cfg.get("context_files"):
            args.append("--no-context-files")
        if cfg["thinking"]:
            args += ["--thinking", cfg["thinking"]]
        if key:
            args += ["--api-key", key]
        try:
            self.proc = subprocess.Popen(
                args, cwd=str(work_dir(cfg)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=_child_env(), creationflags=_flags())
        except Exception as exc:  # noqa: BLE001
            self.proc = None
            return f"PI 起不来：{type(exc).__name__}: {exc}"
        self.started_at = time.time()
        self.ready = False
        self._accepting = True
        threading.Thread(target=self._read_stdout, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True).start()
        self.last_used = time.time()
        return "已启动"

    def stop(self) -> None:
        with _lock:
            p = self.proc
            if p is not None and p.poll() is None:
                try:
                    p.kill()
                    p.wait(timeout=5)
                except Exception:
                    # Do not detach a process that could still execute tools.
                    return
            self._fail_all_running("PI 进程已停止，结果未核验")
            self.proc = None
            self.cur = None
            self.ready = False

    # ── IO ──
    def _send(self, obj: dict) -> bool:
        try:
            assert self.proc is not None and self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except Exception as exc:  # noqa: BLE001
            self._accepting = False
            self._fail_all_running(f"发不出去：{type(exc).__name__}: {exc}")
            return False

    def _read_stdout(self, p) -> None:
        if p is None or p.stdout is None:
            return
        for raw in p.stdout:
            line = raw.rstrip("\r\n")
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            try:
                with _lock:
                    if self.proc is not p:
                        return
                    self._on_event(ev)
            except Exception:  # noqa: BLE001
                pass
        # A retired reader must never finish work belonging to a new process.
        with _lock:
            if self.proc is p:
                self._accepting = False
                self._fail_all_running("PI 进程退出了，结果未核验")

    def _read_stderr(self, p) -> None:
        if p is None or p.stderr is None:
            return
        try:
            for line in p.stderr:
                with _lock:
                    if self.proc is not p:
                        return
                    self.stderr_tail = (self.stderr_tail + line)[-1500:]
        except Exception:  # noqa: BLE001
            pass

    # ── 事件处理 ──
    def _job(self, jid: Optional[str]) -> Optional[dict]:
        if jid and jid in self.jobs:
            return self.jobs[jid]
        return self.jobs.get(self.cur) if self.cur else None

    def _on_event(self, ev: dict) -> None:
        with _lock:
            self._handle_event(ev)

    def _handle_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "message_update":
            d = ev.get("assistantMessageEvent") or {}
            if d.get("type") == "text_delta":
                job = self._job(self.cur)
                if job is None:
                    return
                delta = str(d.get("delta") or "")
                if not delta:
                    return
                if job["first_delta_s"] is None:
                    job["first_delta_s"] = round(time.time() - job["t0"], 2)
                job["text"] += delta
                _emit_listeners(job["id"], "delta", {"delta": delta})
        elif t == "tool_execution_start":
            job = self._job(self.cur)
            if job is None:
                return
            job["tools"].append({"name": ev.get("toolName"), "args": ev.get("args"),
                                 "call_id": ev.get("toolCallId"),
                                 "t0": time.time(), "ok": None, "out": ""})
            _emit_listeners(job["id"], "tool", {"name": ev.get("toolName"), "args": ev.get("args")})
        elif t == "tool_execution_end":
            job = self._job(self.cur)
            if job is None:
                return
            cid = ev.get("toolCallId")
            for it in reversed(job["tools"]):
                if it.get("ok") is None and (it.get("call_id") == cid if cid else it.get("name") == ev.get("toolName")):
                    it["ok"] = not bool(ev.get("isError"))
                    it["ms"] = round((time.time() - it["t0"]) * 1000)
                    it["out"] = _result_text(ev.get("result"))[:300]
                    break
        elif t == "assistant_start" or t == "agent_start":
            self.ready = True
        elif t == "auto_retry_start":
            job = self._job(self.cur)
            if job is not None:
                job["retries"] += 1
                job["error"] = str(ev.get("errorMessage") or "")
        elif t == "response":
            job = self.jobs.get(str(ev.get("id") or "")) if ev.get("id") else None
            if job is not None and ev.get("success") is False:
                self._finish(job, "failed", str(ev.get("error") or "prompt 被拒"))
        elif t == "agent_settled":
            job = self._job(self.cur)
            if job is not None:
                self._finish(job)

    def _finish(self, job: dict, state: str | None = None, error: str = "") -> None:
        if job["state"] not in ("running", "cancelling"):
            return
        if state is None:
            if job["state"] == "cancelling":
                state = "aborted"
            elif job["text"].strip() or job["tools"]:
                # RPC settled is not evidence of a changed file or a passing test.
                state = "partial"
                error = error or "执行结束，文件改动与测试结果待核验"
            else:
                state = "failed"
                error = error or "模型没有返回有效输出"
        job["state"] = state
        if error:
            job["error"] = error
        job["done_s"] = round(time.time() - job["t0"], 2)
        if self.cur == job["id"]:
            self.cur = None
        self.last_used = time.time()
        job["receipt_persisted"] = self.receipts.update(job)
        if not job["receipt_persisted"]:
            job["state"] = "unconfirmed"
            job["error"] = "终态回执未落盘，结果未确认"
        _emit_listeners(job["id"], "done", self.snapshot(job["id"]))
        self._hook(job)

    def _fail_all_running(self, why: str) -> None:
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job["state"] in ("running", "cancelling"):
                self._finish(job, "failed", why)

    def _hook(self, job: dict) -> None:
        if not _HOOK:
            return
        ev = {"id": job["id"], "kind": "code", "status": job["state"], "goal": job["prompt"][:120],
              "summary": self.summary(job)}
        try:
            _HOOK(ev)
        except Exception:  # noqa: BLE001
            pass

    # ── 对外动作 ──
    def submit(self, prompt: str, where: str = "") -> dict:
        """开一单。正在跑就 steer（改口），不另起一条流。"""
        p = str(prompt or "").strip()
        if not p:
            return {"error": "要我写什么？说一句。"}
        with _lock:
            if self.alive() and not self._accepting:
                self.stop()
                if self.alive():
                    return {"error": "旧进程状态未确认，已禁止新任务。"}
            if not self.alive():
                why = self.start()
                if not self.alive():
                    return {"error": why}
            if self.cur and (self.jobs.get(self.cur) or {}).get("state") == "cancelling":
                return {"error": "上一任务正在取消，等终态回执后再开新任务。"}
            if self.cur and (self.jobs.get(self.cur) or {}).get("state") == "running":
                msg = f"（方向有变）{p}" if not where else f"（方向有变，工作目录 {where}）{p}"
                job = self.jobs[self.cur]
                if not self._send({"type": "steer", "message": msg}):
                    return {"error": "方向更新发送失败，结果未确认。"}
                job.setdefault("steers", []).append(p[:200])
                return {"id": job["id"], "steered": True}
            self._counter += 1
            jid = "code-" + uuid.uuid4().hex
            msg = p if not where else f"（工作目录：{where}）\n{p}"
            job = {"id": jid, "prompt": p, "state": "running", "text": "", "tools": [],
                   "error": "", "retries": 0, "steers": [], "t0": time.time(),
                   "first_delta_s": None, "done_s": None}
            if not self.receipts.create(job):
                return {"error": "任务账本不可写，未发送编码任务。"}
            job["receipt_persisted"] = True
            self.jobs[jid] = job
            self.order.append(jid)
            while len(self.order) > MAX_JOBS:
                old = self.order.pop(0)
                if old != self.cur:
                    self.jobs.pop(old, None)
            self.cur = jid
            if not self._send({"type": "prompt", "id": jid, "message": msg}):
                return {"error": "任务发送失败，结果未确认。"}
            _emit_listeners(jid, "state", {"state": "running"})
            return {"id": jid}

    def steer(self, text: str) -> dict:
        t = str(text or "").strip()
        if not t:
            return {"error": "要改什么？"}
        with _lock:
            if not self.alive() or not self.cur:
                return {"error": "现在没有在写的活。"}
            job = self.jobs.get(self.cur) or {}
            if job.get("state") != "running":
                return {"error": "任务未处于执行中。"}
            if not self._send({"type": "steer", "message": t}):
                return {"error": "方向更新发送失败，结果未确认。"}
            job.setdefault("steers", []).append(t[:200])
            return {"id": job["id"]}

    def abort(self) -> dict:
        with _lock:
            job = self.jobs.get(self.cur) if self.cur else None
            if not self.alive() or job is None:
                return {"error": "现在没有在写的活。"}
            if job["state"] == "cancelling":
                return {"id": job["id"], "state": "cancelling"}
            if not self._send({"type": "abort"}):
                return {"error": "取消请求发送失败，结果未确认。"}
            job["state"] = "cancelling"
            job["cancel_requested_at"] = time.time()
            job["receipt_persisted"] = self.receipts.update(job)
            _emit_listeners(job["id"], "state", {"state": "cancelling"})
            return {"id": job["id"], "state": "cancelling"}

    # ── 读数 ──
    def snapshot(self, jid: str) -> dict:
        j = self.jobs.get(jid)
        if j is None:
            return self.receipts.get(jid) or {"id": jid, "state": None}
        return {"id": jid, "state": j.get("state"), "receipt_persisted": j.get("receipt_persisted", False), "verified": False, "text": j.get("text", ""),
                "tools": [{"name": t.get("name"), "ok": t.get("ok"), "ms": t.get("ms")} for t in j.get("tools", [])],
                "error": j.get("error", ""), "first_delta_s": j.get("first_delta_s"), "done_s": j.get("done_s")}

    def summary(self, j: dict) -> str:
        txt = " ".join((j.get("text") or "").split())
        tools = j.get("tools") or []
        tn = "、".join(dict.fromkeys(str(t.get("name")) for t in tools if t.get("name")))
        if j.get("state") == "done":
            base = txt[-160:] if txt else "改完了"
            return (f"[{tn}] {base}" if tn else base)[:240]
        if j.get("state") == "unconfirmed":
            return "终态回执未落盘，结果未确认"
        if j.get("state") == "partial":
            return "执行结束，文件改动与测试结果待核验" + (f"｜{tn}" if tn else "")
        if j.get("state") == "cancelling":
            return "取消请求已发送，等待终态"
        if j.get("state") == "aborted":
            return "已停" + (f"（前面写了：{txt[-80:]}）" if txt else "")
        if j.get("state") == "failed":
            return "没写成：" + (str(j.get("error") or "")[:120] or "原因不明")
        return txt[-120:]

    def wait_first(self, jid: str, timeout_s: float = 4.0) -> dict:
        """等到第一段文字/工具动作出来，或者超时——用来给「立刻响应」一个回执。"""
        t = time.time()
        while time.time() - t < max(0.0, float(timeout_s)):
            j = self.jobs.get(jid)
            if not j:
                break
            if j["state"] != "running" or j["text"].strip() or j["tools"]:
                break
            time.sleep(0.05)
        j = self.jobs.get(jid) or {}
        return {"id": jid, "state": j.get("state"), "text": j.get("text", ""),
                "tools": len(j.get("tools") or []), "first_delta_s": j.get("first_delta_s"),
                "error": j.get("error", "")}

    def status(self) -> dict:
        cur = self.jobs.get(self.cur) if self.cur else None
        return {"alive": self.alive(), "busy": bool(cur), "cur": self.cur,
                "text": (cur or {}).get("text", "")[-200:] if cur else "",
                "pid": self.proc.pid if self.alive() and self.proc else 0,
                "jobs": len(self.jobs)}


def _result_text(result: Any) -> str:
    if not isinstance(result, dict):
        return str(result or "")
    out = []
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            out.append(str(c.get("text") or ""))
    return "\n".join(out).strip()


# ─────────────────────────── 单例 ───────────────────────────

_SWEEPER: Optional[threading.Thread] = None


def engine() -> CodeEngine:
    global _ENGINE, _SWEEPER
    with _lock:
        if _ENGINE is None:
            _ENGINE = CodeEngine()
        if _SWEEPER is None or not _SWEEPER.is_alive():
            _SWEEPER = threading.Thread(target=idle_sweeper, daemon=True)
            _SWEEPER.start()
        return _ENGINE


def reset() -> None:
    """测试用：关掉并清空单例。"""
    global _ENGINE
    with _lock:
        if _ENGINE is not None:
            _ENGINE.stop()
            if _ENGINE.alive():
                return
        _ENGINE = None


def idle_sweeper() -> None:
    """后台巡一次：跑太久的活 abort；闲太久的进程收掉。"""
    while True:
        time.sleep(30)
        with _lock:
            e = _ENGINE
            if e is None or not e.alive():
                continue
            now = time.time()
            for jid in list(e.order):
                j = e.jobs.get(jid)
                if j and j["state"] == "running" and now - j["t0"] > MAX_JOB_S:
                    e.abort()
                elif j and j["state"] == "cancelling" and now - j.get("cancel_requested_at", now) > 60:
                    # Stalled cancel: retire the worker only if its process actually stops.
                    e.stop()
            if e.cur is None and now - e.last_used > IDLE_SHUTDOWN_S:
                e.stop()
