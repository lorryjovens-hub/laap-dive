# -*- coding: utf-8 -*-
"""工具工坊 —— 用户自造工具（聊天 → 写代码 → 验收 → 装成工具 → 能调用 的闭环）。

## 为什么要有它

lorry 说：「要增加和她聊天增加工具和开发代码安装的闭环回路」。
以前 delegate_task(kind=code) 只会写一个文件（hello_laap.py），写完就躺在
工作区里，我（dive）手上并不会多出一件能用的本事 —— 那只是「写代码」，不是
「长出工具」。这里补上后半段：

    make_tool(name, description, goal, input_hint)
      → 慢脑（LaapCoder + 独立验收）在 _state/dive-tools/<name>/ 写 run.py
      → 任务 done 时 on_task_done 把 tool.json 的 status 从 building 改成 active
      → build_tools() 下一次就把这个工具摆进工具表，模型可以像别的一样调它
      → run(name, {"input": ...})：子进程跑 run.py，stdout 就是工具返回的文本

## 存在哪

    _state/dive-tools/<name>/tool.json   {"name","description","input_hint","status","created","task_id"}
    _state/dive-tools/<name>/run.py     约定：python run.py '{"input":"..."}' → stdout 是人话结果

status: building（还在造，不进工具表）→ active（可用）｜failed（没造出来）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
TOOLS_DIR = STATE / "dive-tools"
NO_WINDOW = 0x08000000


def safe_name(name: str) -> str:
    nm = re.sub(r"[^a-z0-9_]", "_", str(name or "").strip().lower())
    nm = re.sub(r"_+", "_", nm).strip("_")
    return nm[:40]


def tool_dir(name: str) -> Path:
    return TOOLS_DIR / safe_name(name)


def _load_manifest(d: Path) -> Dict[str, Any]:
    try:
        return json.loads((d / "tool.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def get(name: str) -> Dict[str, Any]:
    return _load_manifest(tool_dir(name))


def load_all() -> List[Dict[str, Any]]:
    """所有装过（active / building / failed）的工具清单。"""
    if not TOOLS_DIR.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for d in sorted(TOOLS_DIR.iterdir()):
        if d.is_dir():
            m = _load_manifest(d)
            if m.get("name"):
                out.append(m)
    return out


def begin(name: str, description: str = "", input_hint: str = "", task_id: str = "") -> Dict[str, Any]:
    """登记一个「正在造」的工具（此时不进工具表）。"""
    nm = safe_name(name)
    d = tool_dir(nm)
    d.mkdir(parents=True, exist_ok=True)
    m = {
        "name": nm,
        "description": (description or "").strip()[:300],
        "input_hint": (input_hint or "").strip()[:200] or "给这个工具的一句话输入",
        "status": "building",
        "created": time.time(),
        "task_id": task_id,
    }
    (d / "tool.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return m


def on_task_done(name: str, ok: bool, summary: str = "", files: List[str] | None = None) -> str:
    """慢脑回来 → 验收通过就激活，否则标 failed。返回追加给人看的一句话。"""
    nm = safe_name(name)
    m = get(nm)
    if not m:
        return ""
    d = tool_dir(nm)
    script = d / "run.py"
    if ok and script.is_file():
        m["status"] = "active"
        m["activated"] = time.time()
        m["script"] = "run.py"
        m["bytes"] = script.stat().st_size
        (d / "tool.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        return f"新工具「{nm}」已装好，可以直接叫我用它。"
    m["status"] = "failed"
    m["error"] = str(summary or "")[:200]
    (d / "tool.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"工具「{nm}」没造出来（{str(summary or '')[:80]}）。"


def tool_defs() -> List[Dict[str, Any]]:
    """工具表里的样子（只给 active 的）。给模型看的 schema 只要一个 input 字段。"""
    out: List[Dict[str, Any]] = []
    for m in load_all():
        if m.get("status") != "active":
            continue
        out.append({
            "type": "function",
            "name": str(m["name"]),
            "description": (str(m.get("description") or "")[:200] or "用户自造的工具") + "（自造工具）",
            "parameters": {
                "type": "object",
                "properties": {"input": {"type": "string",
                                          "description": str(m.get("input_hint") or "给这个工具的一句话输入")}},
                "required": ["input"],
            },
        })
    return out


def run(name: str, args: dict | None = None, timeout: float = 90.0) -> str:
    """跑一个自造工具。argv[1] = {"input": "..."}；stdout 就是结果文本。"""
    nm = safe_name(name)
    m = get(nm)
    if not m:
        return f"没有名为「{name}」的工具。"
    st = m.get("status")
    if st != "active":
        return f"工具「{nm}」现在状态是 {st}（还没装好/没造出来）。"
    d = tool_dir(nm)
    script = d / "run.py"
    if not script.is_file():
        return f"工具「{nm}」的 run.py 不见了。"
    payload = json.dumps({"input": str((args or {}).get("input") or "")}, ensure_ascii=False)
    try:
        p = subprocess.run([sys.executable, str(script), payload], cwd=str(d),
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return f"工具「{nm}」跑了 {int(timeout)} 秒还没完，掐了。"
    out = (p.stdout or "").strip()
    if p.returncode != 0 and not out:
        return f"工具「{nm}」出错：{(p.stderr or '').strip()[-300:]}"
    return out[:4000] or f"工具「{nm}」没有输出。"


def as_text() -> str:
    """给人看的一行清单（my_tools 工具用）。"""
    rows = load_all()
    if not rows:
        return "还没有自造工具。想加什么工具，说一句让它做就行。"
    label = {"active": "可用", "building": "在造", "failed": "没造出来"}
    lines = [f"自造工具（{len(rows)} 个）："]
    for m in rows:
        lines.append(f"· {m['name']}｜{label.get(m.get('status'), m.get('status'))}｜{m.get('description') or ''}")
    return "\n".join(lines)


def remove(name: str) -> str:
    import shutil

    nm = safe_name(name)
    d = tool_dir(nm)
    if not d.is_dir():
        return f"没有这个工具：{name}"
    shutil.rmtree(d)
    return f"删掉了自造工具「{nm}」。"
