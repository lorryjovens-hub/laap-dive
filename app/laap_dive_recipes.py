# -*- coding: utf-8 -*-
"""LAAP-dive 的任务记忆：一句常用的话 → 一条程序化执行的配方（recipe）。

lorry 说的「我让我的智能体记住这些常用任务，以后程序化编辑能执行，立即打开」：
不是每次让大模型现想，而是**记住一次，之后照着跑**——没有模型推理、毫秒级起步。

存 `_state/dive-recipes.json`。每条配方 = 名字 + 别名 + 一串动作（一句话一个）。
动作解析（自然中文，容错）：
    打开微信                    → open_app
    打开 bing.com               → browser_goto（含点号/斜杠/http 的算网址）
    用浏览器打开 https://x.com   → browser_goto
    点击 第一个视频              → browser_click
    输入 流浪地球 / 搜索 流浪地球 → browser_type(+回车)
    等 2 秒 / 等待两秒           → 睡
    运行 <命令>                  → run_command（executor）
    说 <一句话>                  → 只进回执（模型会念出来）
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
try:
    import laap_dive_paths as _P  # noqa: PLC0415
    LAAP = _P.laap_root()
except Exception:  # noqa: BLE001
    LAAP = Path.home() / ".laap"
RECIPE_FILE = Path(os.environ.get("LAAP_DIVE_RECIPES") or (HERE / "_state" / "dive-recipes.json"))
_LOCK = threading.RLock()

_URL_RE = re.compile(r"(https?://\S+|www\.\S+|\b[\w-]+\.(?:com|cn|net|org|io|me|tv|cc|ai)(?:/\S*)?\b)")


def _load() -> Dict[str, Any]:
    try:
        d = json.loads(RECIPE_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("recipes"), list):
            return d
    except Exception:  # noqa: BLE001
        pass
    return {"recipes": []}


def _save(d: Dict[str, Any]) -> None:
    RECIPE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = RECIPE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, RECIPE_FILE)


def _norm(s: str) -> str:
    return re.sub(r"[\s，。,.、；;:：!！?？'\"“”‘’]", "", str(s or "")).lower()


def list_recipes() -> str:
    d = _load()
    rs = d.get("recipes") or []
    if not rs:
        return "还没记住任何常用任务。"
    lines = []
    for r in rs:
        acts = " → ".join(r.get("actions") or [])
        lines.append(f"• {r.get('name')}（说了 {r.get('hits', 0)} 次）：{acts[:160]}")
    return "记住的常用任务：\n" + "\n".join(lines)


def remember_recipe(name: str, actions: List[str], aliases: Optional[List[str]] = None) -> str:
    nm = str(name or "").strip()
    if not nm:
        return "配方得有个名字。"
    if isinstance(actions, str):
        actions = [a for a in re.split(r"[；;\n]|→|->", actions) if a.strip()]
    acts = [str(a).strip() for a in (actions or []) if str(a).strip()]
    if not acts:
        return "配方里没有动作。"
    als = [str(a).strip() for a in (aliases or []) if str(a).strip()]
    with _LOCK:
        d = _load()
        rs = d["recipes"]
        # 同名 → 覆盖（改配方）；否则新增
        cur = next((r for r in rs if _norm(r.get("name")) == _norm(nm)), None)
        if cur:
            cur["actions"] = acts
            cur["aliases"] = als
            cur["updated"] = time.time()
            out = f"改好了"
        else:
            rs.append({"id": "rc-" + uuid.uuid4().hex[:6], "name": nm, "aliases": als, "actions": acts,
                       "created": time.time(), "updated": time.time(), "hits": 0})
            out = "记住了"
        _save(d)
    return f"{out}：「{nm}」= {' → '.join(acts[:8])}。以后说「{nm}」我就直接照着跑。"


def _find(name: str) -> Optional[Dict[str, Any]]:
    q = _norm(name)
    if not q:
        return None
    rs = _load().get("recipes") or []
    best, best_score = None, 0.0
    for r in rs:
        cands = [r.get("name") or ""] + list(r.get("aliases") or [])
        for c in cands:
            nc = _norm(c)
            if not nc:
                continue
            if nc == q or q in nc or nc in q:
                score = 1.0 if nc == q else 0.9
            else:
                score = difflib.SequenceMatcher(None, q, nc).ratio()
            if score > best_score:
                best, best_score = r, score
    return best if best_score >= 0.72 else None


# ───────────────────────── 动作解析与执行 ─────────────────────────

def _parse_action(a: str) -> Dict[str, Any]:
    t = a.strip()
    low = t.lower()
    m = re.match(r"^(?:等|等待)\s*([0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十]+)\s*秒?$", t)
    if m:
        raw = m.group(1)
        cn = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        sec = float(raw) if re.match(r"^[0-9.]+$", raw) else float(cn.get(raw, 1))
        return {"op": "wait", "sec": min(max(sec, 0.2), 30.0)}
    if low.startswith(("说", "念", "say")):
        return {"op": "say", "text": re.sub(r"^(说|念|say)[:：\s]*", "", t, flags=re.I).strip()}
    if low.startswith(("运行", "执行命令", "运行命令", "命令", "run")):
        return {"op": "run", "cmd": re.sub(r"^(运行命令|运行|执行命令|命令|run)[:：\s]*", "", t, flags=re.I).strip()}
    if low.startswith(("点击", "点开", "点", "click")):
        return {"op": "click", "target": re.sub(r"^(point to|click|点击|点开|点)[:：\s]*", "", t, flags=re.I).strip()}
    if low.startswith(("输入", "搜索", "搜", "填", "type")):
        return {"op": "type", "text": re.sub(r"^(输入|搜索|搜|填|type)[:：\s]*", "", t, flags=re.I).strip()}
    if low.startswith(("用浏览器打开", "浏览器打开", "访问", "网页", "browser")):
        body = re.sub(r"^(用浏览器打开|浏览器打开|访问|网页|browser|open)[:：\s]*", "", t, flags=re.I).strip()
        return {"op": "goto", "url": body}
    if low.startswith(("打开网址", "打开链接", "打开网页", "打开")):
        body = re.sub(r"^(打开网址|打开链接|打开网页|打开|open)[:：\s]*", "", t, flags=re.I).strip()
        if _URL_RE.search(body):
            return {"op": "goto", "url": body}
        return {"op": "app", "name": body}
    if _URL_RE.search(t):
        return {"op": "goto", "url": t}
    return {"op": "app", "name": t}


def run_recipe(name: str) -> str:
    rec = _find(name)
    if not rec:
        return f"没记住叫「{name}」的任务。可以先让我记：remember_recipe。"
    import laap_dive_tools as DT  # noqa: PLC0415

    steps_ok: list[str] = []
    steps_bad: list[str] = []
    said: list[str] = []
    for a in rec.get("actions") or []:
        spec = _parse_action(a)
        op = spec["op"]
        try:
            if op == "wait":
                time.sleep(spec["sec"])
                steps_ok.append(f"等{spec['sec']:g}秒")
            elif op == "say":
                said.append(spec["text"])
            elif op == "app":
                r = DT.open_app(spec["name"])
                (steps_ok if "失败" not in r and "不可达" not in r and "没启动" not in r else steps_bad).append(f"打开{spec['name']}")
            elif op == "goto":
                import laap_dive_web as W  # noqa: PLC0415

                r = W.browser_goto(spec["url"])
                (steps_ok if ("失败" not in r and "不可达" not in r) else steps_bad).append(f"打开{spec['url']}")
            elif op == "click":
                import laap_dive_web as W  # noqa: PLC0415

                r = W.browser_click(spec["target"])
                (steps_ok if "没找到" not in r and "失败" not in r else steps_bad).append(f"点{spec['target']}")
            elif op == "type":
                import laap_dive_web as W  # noqa: PLC0415

                r = W.browser_type(spec["text"], "", True)
                (steps_ok if "失败" not in r and "没找到" not in r else steps_bad).append(f"输入{spec['text']}")
            elif op == "run":
                r = DT.run_command(spec["cmd"])
                (steps_ok if "失败" not in r and "不可达" not in r else steps_bad).append(f"运行 {spec['cmd'][:20]}")
            else:
                steps_bad.append(f"不认识:{a}")
        except Exception as exc:  # noqa: BLE001
            steps_bad.append(f"{a}（{type(exc).__name__}）")
    with _LOCK:
        d = _load()
        for r in d["recipes"]:
            if r.get("id") == rec.get("id"):
                r["hits"] = int(r.get("hits", 0)) + 1
                r["last_used"] = time.time()
        _save(d)
    bits = []
    if steps_ok:
        bits.append("做完了：" + "、".join(steps_ok))
    if steps_bad:
        bits.append("这几个没成：" + "、".join(steps_bad))
    if said:
        bits.append("要说的话：" + "；".join(said))
    return f"「{rec.get('name')}」" + "；".join(bits or ["跑完了"])


if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        print(list_recipes())
    elif cmd == "run":
        print(run_recipe(" ".join(sys.argv[2:])))
    elif cmd == "remember":
        print(remember_recipe(sys.argv[2], sys.argv[3:]))
