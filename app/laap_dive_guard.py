# -*- coding: utf-8 -*-
"""LAAP-dive 安全门 —— 借 DeskDive `src/control/{owner,gate,motion}.rs` 与 Freefall `safety/gate.py`。

四样从 DeskDive 抄来的：
  1. 三档模式   standard（只拦危险动作） / confirm_all（动手前都要点头） / dry_run（只说不做，什么都不改）
  2. Calm 守卫  点击/打字这类「落到屏幕上」的动作，动手前先静一静（默认 300ms）——
                这 300ms 是留给 lorry 打断的窗口：他说话了就撤手（takeover pause）
  3. 重复守卫  同一动作在 repeat_window 秒内重复出现 → 拦下（避免一次听不清连点两次、连发两条）
  4. 风险词地板 就算模型觉得没事，只要目标里有「删除/支付/发送」这类词，也得先问

判定次序照 Freefall：硬拒 → 必确认 → 风险词 → 重复 → 放行。
挂载点只有一个：laap_dive_tools.run_tool（文字脑、语音脑、工具调用全走它）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
STATE_FILE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state")) / "dive-guard-pending.json"

# 只读工具：不碰外界状态，永远放行（列表之外的都算「会改东西」）
READ_ONLY = {
    "web_search", "memory_recall", "screen_snapshot", "screen_tokens", "screen_annotate",
    "see_screen", "see_camera", "see_image", "browser_read", "browser_look",
    "list_recipes", "task_status", "laap_tool_search", "skill_route", "skill_read",
    "search_skills", "read_skill", "google_search", "web_fetch", "recall",
}
# 「落到屏幕上」的动作：Calm 守卫只盯它们
UI_TOOLS = {"click", "type_text", "press_keys", "fast_steps", "browser_click", "browser_type", "browser_key", "pc_click", "pc_type"}
# 这些工具本身就是有后果的（即便参数里没有风险词）
ALWAYS_CONFIRM_IN_STANDARD: set = set()

# 永远拒的命令形态（不怕确认，因为确认也来不及）
HARD_DENY = [
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+(/|/\*|~|\$home|c:\\|d:\\)",
    r"\b(format|mkfs|fdisk|parted)\b\s+[a-z]:",
    r"\b(del|erase)\b\s+.*(/[sq]/|[a-z]:\\)",           # del /s /q C:\... / rd /s
    r"\brd\s+/s\b", r"\brmdir\s+/s\b",
    r"\b(shutdown|restart-computer|stop-computer)\b",
    r"\b(bcdedit|diskpart|vssadmin\s+delete|wbadmin\s+delete|cipher\s+/w)\b",
    r"\breg\s+delete\b",
    r"remove-item\b.*-recurse\b",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;",
    r"\.\.\s*>", r">\s*/dev/sd", r">\s*\\\\\.\\physicaldrive",
    r"\bnet\s+user\b.*(/add|/delete)", r"\bnet\s+localgroup\b.*/add",
    r"\btakeown\b.*/r\b", r"\bicacls\b.*(/reset|/grant\s+everyone)",
    r"\bgit\s+push\s+.*--force", r"\bgit\s+reset\s+--hard",
]
# 风险词（中/英）：命中 → 要点头
RISKY_WORDS = (
    "删除", "删掉", "移除", "清空", "格式化", "卸载", "关机", "重启", "重置", "覆盖", "抹掉",
    "支付", "付款", "转账", "下单", "购买", "充值", "退款", "转账",
    "发送", "发给", "提交", "上传", "发布", "群发",
    "授权", "登录", "密码", "验证码", "身份证", "银行卡",
    "delete", "remove", "format", "uninstall", "shutdown", "reboot", "reset", "overwrite",
    "pay", "transfer", "purchase", "buy", "send", "submit", "upload", "publish", "post ",
    "password", "token", "credential", "secret",
)
# 否定句不算（「不要删除」里也有「删除」两字）
_NEG = re.compile(r"(不|别|勿|没|不要|别去|不用|don'?t|not|no|never)\s*$", re.I)

_LOCK = threading.RLock()
_ST: Dict[str, Any] = {"speech_t": 0.0, "recent": [], "pending": {}, "allow_once": set(), "speaking": False}


# ───────────────────────── 设置 ─────────────────────────

def _g() -> Dict[str, Any]:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return dict((S.load().get("guard") or {}))
    except Exception:  # noqa: BLE001
        return {}


def mode() -> str:
    m = str(_g().get("mode") or "standard").lower()
    return m if m in ("standard", "confirm_all", "dry_run") else "standard"


def calm_ms() -> int:
    try:
        return max(0, min(3000, int(_g().get("calm_ms", 300))))
    except Exception:  # noqa: BLE001
        return 300


def repeat_window_s() -> float:
    try:
        return max(0.0, float(_g().get("repeat_window_s", 8.0)))
    except Exception:  # noqa: BLE001
        return 8.0


def takeover_pause_on() -> bool:
    return bool(_g().get("takeover_pause", True))


# ───────────────────────── 接管 / 打断 ─────────────────────────

def note_user_speech() -> None:
    """用户在说话（VAD 检到人声 / 收到他的转写）。Calm 窗口里他开口 = 撤手。"""
    with _LOCK:
        _ST["speech_t"] = time.time()


def note_user_text(text: str) -> None:
    """收到用户一句话（转写）。顺带识别「确认」：把挂起的点头项标成可放行。"""
    note_user_speech()
    take_confirm(text)


def user_speaking(within: float = 1.2) -> bool:
    return (time.time() - _ST["speech_t"]) < within


# ───────────────────────── 判定 ─────────────────────────

def _args_text(tool: str, args: Dict[str, Any]) -> str:
    try:
        return tool + " " + json.dumps(args, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return tool + " " + str(args)


def _hits_risky(text: str) -> Optional[str]:
    low = text.lower()
    for w in RISKY_WORDS:
        for m in re.finditer(re.escape(w.lower()), low):
            head = low[max(0, m.start() - 4):m.start()]
            if _NEG.search(head):
                continue
            return w
    return None


def _hard_deny(text: str) -> Optional[str]:
    for pat in HARD_DENY:
        if re.search(pat, text, re.I):
            return pat
    return None


def evaluate(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """返回 {verdict: allow|confirm|block, reason, code?}。"""
    mode_ = mode()
    if tool in READ_ONLY:
        return {"verdict": "allow", "reason": "read-only"}
    txt = _args_text(tool, args or {})

    pat = _hard_deny(txt)
    if pat:
        return {"verdict": "block", "reason": f"危险动作，永远拒绝（命中 {pat[:40]}）"}

    if mode_ == "dry_run":
        return {"verdict": "block", "reason": "dry_run 模式：只说不做，这次不动手"}

    with _LOCK:
        ao = _ST["allow_once"]
        if (tool, json.dumps(args or {}, sort_keys=True, ensure_ascii=False)) in ao:
            ao.discard((tool, json.dumps(args or {}, sort_keys=True, ensure_ascii=False)))
            return {"verdict": "allow", "reason": "刚刚点过头"}

    # 必确认：confirm_all 模式下所有会改东西的动作
    if mode_ == "confirm_all":
        return _ask(tool, args, "confirm_all 模式：动手前要先问")

    if tool in ALWAYS_CONFIRM_IN_STANDARD:
        return _ask(tool, args, "这类动作要点头")

    w = _hits_risky(txt)
    if w:
        return _ask(tool, args, f"碰到风险词「{w}」")

    # 重复守卫：同一个动作在窗口里已经跑过 → 拦下
    win = repeat_window_s()
    if win > 0:
        key = (tool, json.dumps(args or {}, sort_keys=True, ensure_ascii=False))
        now = time.time()
        with _LOCK:
            _ST["recent"] = [(k, t) for k, t in _ST["recent"] if now - t < win]
            for k, _t in _ST["recent"]:
                if k == key:
                    return {"verdict": "block", "reason": f"同一动作 {win:.0f} 秒内已经做过一次，不重复做（防重复点击/连发）"}
    return {"verdict": "allow", "reason": "ok"}


def _ask(tool: str, args: Dict[str, Any], why: str) -> Dict[str, Any]:
    code = "%04x" % (int(time.time() * 1000) & 0xFFFF)
    with _LOCK:
        _ST["pending"][code] = {"tool": tool, "args": args or {}, "ts": time.time()}
        # 只留最近 5 条挂起的
        items = sorted(_ST["pending"].items(), key=lambda kv: kv[1]["ts"])[-5:]
        _ST["pending"] = dict(items)
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(_ST["pending"], ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return {"verdict": "confirm", "reason": why, "code": code}


def mark_done(tool: str, args: Dict[str, Any]) -> None:
    """放行并执行之后记一笔——给重复守卫用。"""
    key = (tool, json.dumps(args or {}, sort_keys=True, ensure_ascii=False))
    with _LOCK:
        _ST["recent"].append((key, time.time()))
        _ST["recent"] = _ST["recent"][-50:]


def take_confirm(text: str) -> List[Dict[str, Any]]:
    """用户这一句如果是「确认…」→ 把挂起的项放行（allow_once）并返回它们。"""
    t = (text or "").strip()
    if not t or not re.match(r"^(确认|确定|可以|好吧|好|执行|同意|没问题|行|confirm|yes|ok)", t, re.I):
        return []
    with _LOCK:
        if not _ST["pending"]:
            return []
        # 带验证码就只认那一条；否则取最早的那条
        code = None
        for c in list(_ST["pending"]):
            if c in t:
                code = c
                break
        if code is None:
            code = sorted(_ST["pending"].items(), key=lambda kv: kv[1]["ts"])[0][0]
        it = _ST["pending"].pop(code)
        _ST["allow_once"].add((it["tool"], json.dumps(it.get("args") or {}, sort_keys=True, ensure_ascii=False)))
    try:
        STATE_FILE.write_text(json.dumps(_ST["pending"], ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return [dict(it, code=code)]


def calm_wait(tool: str) -> Tuple[bool, str]:
    """UI 动作前的静一静。返回 (能不能动手, 原因)。"""
    ms = calm_ms() if tool in UI_TOOLS else 0
    if ms <= 0:
        return True, ""
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        if takeover_pause_on() and user_speaking():
            return False, "lorry 在说话，这步先撤手（takeover pause）"
        time.sleep(0.05)
    return True, ""


def snapshot() -> Dict[str, Any]:
    with _LOCK:
        return {"mode": mode(), "calm_ms": calm_ms(), "repeat_window_s": repeat_window_s(),
                "pending": len(_ST["pending"]), "recent": len(_ST["recent"])}


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "snap"
    if cmd == "snap":
        print(snapshot())
    elif cmd == "eval":
        print(evaluate(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}))
