# -*- coding: utf-8 -*-
"""LAAP-dive 慢脑工人：一件活一个进程。由 laap_dive_brain.SlowBrain.submit() 拉起。

用法：python laap_dive_worker.py --id <task_id> [--out result.json]

它只做三件事：读任务 → 干活 → 把结论写回 `_state/dive-tasks/<id>.json`（和 --out）。
  kind=code   → laap_plugins.devagent.dev_code_do（LaapCoder 子进程 + 独立验收门）
  kind=agent  → laap_agent_pro.run（长程执行体：有计划、有工具、能自己纠偏）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASKS_DIR = Path(os.environ.get("LAAP_DIVE_TASKS") or (HERE / "_state" / "dive-tasks"))
WORK_DIR = Path(os.environ.get("LAAP_DIVE_WORK") or (HERE / "_state" / "dive-workspace"))
LOG = HERE / "_scratch" / "laap-dive-brain.log"


def _log(tag: str, msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] [worker:{tag}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def _laap_root() -> Path:
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        return _P.laap_root()
    except Exception:  # noqa: BLE001
        return Path.home() / ".laap"


def _full_laap_roots() -> list[str]:
    """「完整 LAAP 环境」在哪：laap_plugins / laap_agent_pro / laap.coder 的根。

    它们不在 laap-dive 仓库里，在 LAAP 主仓的 laap-hardware/ 下：
      laap_plugins.devagent  → 写代码的入口（kind=code）
      laap_agent_pro         → 长程执行体（kind=agent）
      laap.coder.engine      → LaapCoder（laap_coder_run.py 调它）
    打包版会自带一份 kit/（kit/laap + kit/laap-hardware），所以两边都找。
    """
    cands: list[Path] = []
    for env in ("LAAP_DIVE_KIT", "LAAP_HARDWARE_DIR"):
        v = (os.environ.get(env) or "").strip()
        if v:
            cands.append(Path(v))
    pkg = HERE.parent
    for base in (pkg, Path(os.environ.get("LAAP_ROOT") or pkg)):
        cands += [base / "kit" / "laap-hardware", base / "laap-hardware"]
    cands.append(_laap_root() / "laap-hardware")
    out: list[str] = []
    for c in cands:
        if c.is_dir() and (c / "laap_plugins").is_dir() and str(c) not in out:
            out.append(str(c))
    return out


def _bootstrap() -> None:
    paths: list[str] = []
    for hw in _full_laap_roots():
        paths += [hw, str(Path(hw).parent)]      # hw 里是 laap_plugins/laap_paths，父级里是 laap 包
    paths += [str(HERE), str(_laap_root())]
    for p in reversed(paths):
        if p not in sys.path:
            sys.path.insert(0, p)


def _save(rec: dict) -> None:
    p = TASKS_DIR / f"{rec['id']}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# ─────────────────────────── kind=code ───────────────────────────
def run_code(goal: str) -> tuple[bool, str, dict]:
    try:
        import laap_plugins.devagent as da  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return False, ("这个安装包没带 LAAP 主仓（laap_plugins.devagent）——code 类型要用完整 LAAP 环境。"
                       "browser / pi / hana 类型可用。"), {"import_error": f"{type(exc).__name__}: {exc}"}

    work = WORK_DIR
    work.mkdir(parents=True, exist_ok=True)
    txt = da.dev_code_do(goal=goal, path=str(work), context="LAAP-dive 语音派下来的代码任务，做完要能直接跑。")
    m = re.search(r"（(\d{8}_\d{6}_\d{3})）", str(txt or ""))
    if not m:
        return False, f"没派出去：{str(txt)[:200]}", {"raw": str(txt)[:400]}
    run_id = m.group(1)
    rec_path = Path.home() / ".laap" / "devagent" / f"{run_id}.json"
    deadline = time.time() + 540
    d: dict = {}
    while time.time() < deadline:
        time.sleep(2)
        try:
            d = json.loads(rec_path.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            d = {}
        if d.get("status") in ("done", "failed"):
            break
    if not d:
        return False, "工人查不到进度记录（devagent 文件没写出来）。", {"run_id": run_id}
    ok = d.get("status") == "done"
    v = d.get("verify") or {}
    ok = ok and bool(v.get("ok"))
    files = [str(f) for f in (d.get("files") or [])]
    run = v.get("run") or {}
    if ok:
        bits = []
        if files:
            bits.append("写好 " + "、".join(Path(f).name for f in files))
        if run:
            bits.append(f"跑通（退出码 {run.get('exit')}）")
        summary = "，".join(bits) + "。"
        out = str(run.get("out") or "").strip().replace("\n", " ")
        if out:
            summary += " 输出：" + out[:80]
    else:
        why = d.get("error") or "；".join(str(x) for x in (v.get("notes") or [])) or d.get("coder_error") or str(d.get("coder_output") or "")
        summary = "没通过验收：" + (str(why).strip()[:200] or "不知道哪里卡住了")
    return ok, summary, {"run_id": run_id, "files": files, "verify": v, "run": run}


# ─────────────────────────── kind=agent ───────────────────────────
def run_agent(goal: str) -> tuple[bool, str, dict]:
    try:
        import laap_agent_pro as AP  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return False, ("这个安装包没带 LAAP 主仓（laap_agent_pro）——agent 类型要用完整 LAAP 环境。"
                       "browser / pi / hana 类型可用。"), {"import_error": f"{type(exc).__name__}: {exc}"}

    t0 = time.time()
    parts: list[str] = []
    tools: list[str] = []
    err = ""
    for ev in AP.run(goal):
        t = str(ev.get("type") or "")
        if t == "text_delta":
            parts.append(str(ev.get("delta") or ""))
        elif t == "tool_call":
            name = str(ev.get("name") or "")
            if name and (not tools or tools[-1] != name):
                tools.append(name)
        elif t == "error":
            err = str(ev.get("message") or ev.get("error") or ev)[:300]
        if time.time() - t0 > 540:
            err = err or "做到 9 分钟还没收尾，先停了"
            break
    text = re.sub(r"\s+", " ", "".join(parts)).strip()
    ok = bool(text) and not err
    summary = text[-260:] if text else (err or "没说出结论")
    return ok, summary, {"tools": tools[:20], "chars": len(text)}


# ─────────────────────────── kind=browser ───────────────────────────
def run_browser(goal: str) -> tuple[bool, str, dict]:
    try:
        import laap_dive_web as W  # noqa: PLC0415
        ok, ans = W.run_agent_task(goal, max_steps=12, time_limit=300)
    except Exception as exc:  # noqa: BLE001
        return False, f"浏览器子智能体起不来（{type(exc).__name__}: {exc}）——检查 playwright 是否装了。", {"kind": "browser"}
    return ok, (ans or "").strip()[:600] or "浏览器子智能体没给出结论", {"kind": "browser"}


# ─────────────────────────── kind=pi ───────────────────────────
def _pi_cli() -> str:
    env = (os.environ.get("LAAP_PI_CLI") or "").strip()
    if env and Path(env).exists():
        return env
    c = Path(r"C:\Users\user\AppData\Roaming\npm\node_modules\@earendil-works\pi-coding-agent\dist\cli.js")
    return str(c) if c.exists() else ""


def run_pi(goal: str) -> tuple[bool, str, dict]:
    """LAAP-PI coding agent（pi -p 非交互）干一件编程活。"""
    js = _pi_cli()
    if not js:
        return False, "找不到 PI CLI（@earendil-works/pi-coding-agent/dist/cli.js）。", {}
    key = ""
    try:
        key = str(json.loads((_laap_root() / "_state" / "llm_keys.json").read_text("utf-8")).get("DEEPSEEK_API_KEY") or "")
    except Exception:  # noqa: BLE001
        pass
    work = WORK_DIR
    work.mkdir(parents=True, exist_ok=True)
    cmd = ["node", js, "-p", "--mode", "text", "--provider", "deepseek", "--model", "deepseek-flash", "--no-session"]
    if key:
        cmd += ["--api-key", key]
    cmd.append(goal)
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=780)
    except subprocess.TimeoutExpired:
        return False, "PI 跑了 13 分钟还没完，掐了。", {}
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    text = re.sub(r"\s+", " ", out).strip()
    ok = p.returncode == 0 and bool(text)
    summary = (text[-300:] if text else (err[-200:] or f"PI 退出码 {p.returncode}"))
    return ok, summary, {"rc": p.returncode, "seconds": round(time.time() - t0, 1)}


# ─────────────────────────── kind=hana ───────────────────────────
def run_hana(goal: str) -> tuple[bool, str, dict]:
    import laap_dive_hana as H  # noqa: PLC0415

    ok, ans = H.ask(goal, timeout=240)
    return ok, re.sub(r"\s+", " ", ans).strip()[:600], {"kind": "hana"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    _bootstrap()
    tp = TASKS_DIR / f"{a.id}.json"
    rec = json.loads(tp.read_text(encoding="utf-8"))
    rec["worker_started"] = time.time()
    _save(rec)
    _log("start", f"{a.id} kind={rec.get('kind')} goal={str(rec.get('goal'))[:80]}")
    t0 = time.time()
    try:
        if rec.get("kind") == "code":
            ok, summary, result = run_code(rec.get("goal") or "")
        elif rec.get("kind") == "browser":
            ok, summary, result = run_browser(rec.get("goal") or "")
        elif rec.get("kind") == "pi":
            ok, summary, result = run_pi(rec.get("goal") or "")
        elif rec.get("kind") == "hana":
            ok, summary, result = run_hana(rec.get("goal") or "")
        else:
            ok, summary, result = run_agent(rec.get("goal") or "")
    except Exception as exc:  # noqa: BLE001
        ok = False
        summary = f"工人自己出错了：{type(exc).__name__}: {exc}"
        result = {"trace": traceback.format_exc()[-1200:]}
    rec.update({
        "status": "done" if ok else "failed",
        "finished": time.time(),
        "duration_s": round(time.time() - t0, 1),
        "summary": summary[:600],
        "result": result,
    })
    _save(rec)
    if a.out:
        try:
            Path(a.out).write_text(json.dumps({"ok": ok, "summary": summary, **result},
                                              ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    _log("end", f"{a.id} ok={ok} {round(time.time() - t0, 1)}s {summary[:120]}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
