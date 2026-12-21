# -*- coding: utf-8 -*-
"""本地快捷动作 —— 不经过模型、不经过小智桥，直接在 Windows 上动手。

来源：DeepDive（github.com/DocWorkBox/DeepDive，MIT）的 floating/{quick-actions,wheel,native-worker}.ps1。
它给的是「一个常驻 PowerShell 工人 + JSON-line 协议」：第一次把 C# 助手编译进进程（约 1~3 秒），
之后每次动作毫秒级。这里包成 Python 模块，并加了中文口令解析（parse_quick）。

为什么要有它
────────────
之前「调音量 / 切标签 / 放大页面 / 滚动」全都要绕道模型 → 工具表 → 小智桥（:18901 → windows-mcp）。
独立安装包里没有桥 → 一开口就是「电脑控制通道不可达」。
悬浮球是直接给用户用的，不能缺这只手：**能不问模型的就本地做**。

动作表（与 quick-actions.ps1 的 -Action 一致）：
  volumeup volumedown mute muteon muteoff
  minimize maximize restore
  nexttab previoustab newtab refresh back forward
  zoomin zoomout zoomreset fullscreen
  mediaplay mediapause
  以及 wheel（direction=up|down, notches=N）

对外
    parse_quick(text) -> dict | None   中文口令 → {"kind":"quick","action":...} / {"kind":"wheel",...} / {"kind":"repeat"}
    try_quick(text)   -> dict | None   先 parse_quick，再处理「再来一点」（30 秒内重复上次音量/缩放）
    do(plan)          -> dict          真正执行（调 PowerShell 工人）
    run(text_or_action) -> dict        一步到位的入口（给工具表用）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "scripts"
WORKER = SCRIPTS / "native-worker.ps1"

_LAST = {"action": "", "at": 0.0}   # 上下文记忆：30 秒内「再来一点」复用上次动作
_LOCK = threading.Lock()
_PROC = None
_BUF = ""
_SEQ = 0
_PENDING: dict = {}


def _ps() -> str | None:
    for n in ("powershell.exe", "powershell", "pwsh"):
        from shutil import which
        p = which(n)
        if p:
            return p
    return None


def available() -> bool:
    return WORKER.exists() and _ps() is not None


# ─────────────────────────── 中文口令解析 ───────────────────────────

def _norm(text: str) -> str:
    t = str(text or "").strip()
    t = re.sub(r"[\s,，。.！!？?、；;：:~～\"'“”‘’]+", "", t)
    return t


_POLITE = r"(?:请|麻烦|帮我|给我|请你|你帮我|能不能帮我|可以帮我|能不能|可以)?"
_WIN_TOK = r"(?:当前|现在|这个|那个|整个|的|把|将|浏览器|chrome|网页|窗口|屏幕|它|界面|一下|吧|掉)"


def parse_quick(text: str) -> dict | None:
    """中文口令 → 动作。只认“能确定意图”的句子；认不出 → None（交给模型）。"""
    n = _norm(text)
    if not n or len(n) > 40:
        return None
    # 媒体
    if re.match(r"^" + _POLITE + r"(?:继续|恢复)(?:播放|放|播)(?:一下)?(?:视频|音乐)?(?:一下|吧|啊)?$", n):
        return {"kind": "quick", "action": "mediaplay", "count": 1}
    if re.match(r"^" + _POLITE + r"暂停(?:播放|放|播|视频|音乐)(?:一下)?(?:视频|音乐)?(?:一下|吧|啊)?$", n):
        return {"kind": "quick", "action": "mediapause", "count": 1}
    # 音量
    if (re.match(r"^" + _POLITE + r"(?:把)?(?:电脑|系统|扬声器)?(?:音量|声音)(?:调高|调大|增大|开大|提高|加大|高一点|大一点|大点|大一些|高一些)(?:一点|点|一些|吧)?$", n)
            or re.match(r"^" + _POLITE + r"(?:调高|调大|增大|提高|加大)(?:一下|一点|点|一些)?(?:电脑|系统|扬声器)?(?:音量|声音)(?:一点|点|一些|吧)?$", n)
            or re.match(r"^(?:声音|音量)大(?:一)?点(?:吧)?$", n)):
        return {"kind": "quick", "action": "volumeup", "count": 2}
    if (re.match(r"^" + _POLITE + r"(?:把)?(?:电脑|系统|扬声器)?(?:音量|声音)(?:调低|调小|减小|开小|降低|小一点|小点|小一些|低一点)(?:一点|点|一些|吧)?$", n)
            or re.match(r"^" + _POLITE + r"(?:调低|调小|减小|降低|关小)(?:一下|一点|点|一些)?(?:电脑|系统|扬声器)?(?:音量|声音)(?:一点|点|一些|吧)?$", n)
            or re.match(r"^(?:声音|音量)小(?:一)?点(?:吧)?$", n)):
        return {"kind": "quick", "action": "volumedown", "count": 2}
    if re.match(r"^" + _POLITE + r"(?:取消静音|解除静音|打开声音|开启声音)(?:一下|吧)?$", n):
        return {"kind": "quick", "action": "muteoff", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:静音|关闭声音)(?:一下|吧)?$", n):
        return {"kind": "quick", "action": "muteon", "count": 1}
    # 窗口（ASR 常把「最小化」听成 最小号/最小好）
    wt = re.sub(r"最小[号好耗后话画划呼]", "最小化", n)
    m = re.match(r"^" + _POLITE + r"(?:" + _WIN_TOK + r")*(取消最大化|最小化|最大化|还原|恢复)(?:" + _WIN_TOK + r")*$", wt)
    if m:
        act = {"最小化": "minimize", "最大化": "maximize"}.get(m.group(1), "restore")
        return {"kind": "quick", "action": act, "count": 1}
    # 标签页 / 页面
    if re.match(r"^" + _POLITE + r"(?:切换|切到|切回)?下(?:一)?个?(?:标签页|标签|tab)(?:吧)?$", n, re.I):
        return {"kind": "quick", "action": "nexttab", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:切换|切到|切回)?上(?:一)?个?(?:标签页|标签|tab)(?:吧)?$", n, re.I):
        return {"kind": "quick", "action": "previoustab", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:新建|新开|打开|开)(?:一个)?(?:新)?(?:标签页|标签|tab)(?:吧)?$", n, re.I):
        return {"kind": "quick", "action": "newtab", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:刷新|重新加载)(?:一下)?(?:当前|这个)?(?:的)?(?:页面|网页)?(?:吧)?$", n):
        return {"kind": "quick", "action": "refresh", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:后退|返回上一页|回到上一页|上一页|返回)(?:一下|吧)?$", n):
        return {"kind": "quick", "action": "back", "count": 1}
    if re.match(r"^" + _POLITE + r"前进(?:一下|吧)?$", n):
        return {"kind": "quick", "action": "forward", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:放大|调大)(?:一下)?(?:当前|这个)?(?:的)?(?:页面|网页|屏幕)?(?:一点|点|一些)?(?:吧)?$", n):
        return {"kind": "quick", "action": "zoomin", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:缩小|调小)(?:一下)?(?:当前|这个)?(?:的)?(?:页面|网页|屏幕)?(?:一点|点|一些)?(?:吧)?$", n):
        return {"kind": "quick", "action": "zoomout", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:重置|恢复|还原)(?:页面|网页)?(?:的)?缩放(?:吧)?$", n):
        return {"kind": "quick", "action": "zoomreset", "count": 1}
    if re.match(r"^" + _POLITE + r"(?:全屏|进入全屏|退出全屏)(?:吧)?$", n):
        return {"kind": "quick", "action": "fullscreen", "count": 1}
    # 滚轮
    if re.match(r"^" + _POLITE + r"(?:向下|往下|向下滚|往下滚|下)(?:滚|翻)?(?:一屏|一点|一下|一页)?(?:吧)?$", n):
        return {"kind": "wheel", "direction": "down", "notches": 15}
    if re.match(r"^" + _POLITE + r"(?:向上|往上|向上滚|往上滚|上)(?:滚|翻)?(?:一屏|一点|一下|一页)?(?:吧)?$", n):
        return {"kind": "wheel", "direction": "up", "notches": 15}
    return None


def try_quick(text: str) -> dict | None:
    """parse_quick + 上下文「再来一点」。"""
    n = _norm(text)
    if re.match(r"^(?:再来一点|再来一次|再大点|再小点|再调大点|再调小点)(?:吧)?$", n):
        last = _LAST.get("action")
        if last and time.time() - _LAST.get("at", 0) <= 30:
            volume = last in ("volumeup", "volumedown")
            return {"kind": "quick", "action": last, "count": 2 if volume else 1}
        return None
    plan = parse_quick(text)
    if plan and plan.get("kind") == "quick":
        _LAST.update(action=plan["action"], at=time.time())
    return plan


# ─────────────────────────── PowerShell 工人 ───────────────────────────

def _worker() -> subprocess.Popen | None:
    global _PROC
    if _PROC is not None and _PROC.poll() is None:
        return _PROC
    ps = _ps()
    if not ps or not WORKER.exists():
        return None
    try:
        _PROC = subprocess.Popen(
            [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(WORKER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return _PROC
    except Exception:  # noqa: BLE001
        _PROC = None
        return None


def _call(payload: dict, timeout: float = 15.0) -> dict:
    """发一行 JSON 给工人，等它回一行。串行（一把锁），失败返回 {ok:False,error}。"""
    global _SEQ
    with _LOCK:
        p = _worker()
        if p is None:
            return {"ok": False, "error": "PowerShell 工人起不来（找不到 powershell.exe 或 scripts/native-worker.ps1）"}
        _SEQ += 1
        rid = str(_SEQ)
        req = dict(payload)
        req["id"] = rid
        try:
            p.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            p.stdin.flush()
        except Exception as exc:  # noqa: BLE001
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": f"写工人 stdin 失败：{type(exc).__name__}: {exc}"}
        deadline = time.time() + timeout
        import threading as _t
        box: dict = {}

        def _read() -> None:
            try:
                box["line"] = p.stdout.readline()
            except Exception as exc:  # noqa: BLE001
                box["err"] = str(exc)

        th = _t.Thread(target=_read, daemon=True)
        th.start()
        th.join(max(0.1, deadline - time.time()))
        if th.is_alive() or not box.get("line"):
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": f"工人 {timeout:.0f}s 没回（第一次调用要编译 C# 助手，可能更久）"}
        line = box["line"].strip()
        if not line:
            return {"ok": False, "error": "工人没输出"}
        try:
            resp = json.loads(line)
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": f"工人回了看不懂的东西：{line[:200]}"}
        return {"ok": bool(resp.get("ok")), "error": str(resp.get("error") or "")}


def do(plan: dict, timeout: float = 15.0) -> dict:
    """执行一个 parse_quick 出来的计划。"""
    if not plan:
        return {"ok": False, "error": "空计划"}
    if plan.get("kind") == "wheel":
        return _call({"kind": "wheel", "direction": plan.get("direction", "down"),
                      "notches": int(plan.get("notches", 15))}, timeout=timeout)
    if plan.get("kind") == "quick":
        target = plan.get("target")
        payload = {"kind": "quick", "action": plan["action"], "count": int(plan.get("count", 1))}
        if target:
            payload["target"] = target
        return _call(payload, timeout=timeout)
    return {"ok": False, "error": f"不认识的动作：{plan.get('kind')}"}


_ACTION_CN = {
    "volumeup": "音量调大了", "volumedown": "音量调小了", "muteon": "静音了", "muteoff": "取消静音了",
    "minimize": "最小化了", "maximize": "最大化了", "restore": "还原了",
    "nexttab": "切到下一个标签了", "previoustab": "切回上一个标签了", "newtab": "开了个新标签",
    "refresh": "刷新了", "back": "后退了", "forward": "前进了",
    "zoomin": "放大了", "zoomout": "缩小了", "zoomreset": "缩放重置了", "fullscreen": "切换了全屏",
    "mediaplay": "继续播放了", "mediapause": "暂停了",
}


def reply_for(plan: dict, res: dict) -> str:
    if res.get("ok"):
        if plan.get("kind") == "wheel":
            return "滚了。" if plan.get("direction") == "down" else "往上滚了。"
        return _ACTION_CN.get(plan.get("action", ""), "做了。")
    return f"没做成：{res.get('error') or '未知原因'}"


def run(text_or_action: str, count: int = 1, target: str = "") -> dict:
    """工具表入口：可以直接给动作名（volumeup），也可以给一句中文口令。"""
    s = str(text_or_action or "").strip()
    plan = None
    if s in _ACTION_CN or s == "wheel":
        plan = {"kind": "quick", "action": s, "count": int(count)}
        if target:
            plan["target"] = target
    else:
        plan = parse_quick(s) or try_quick(s)
    if not plan:
        return {"ok": False, "error": "没认出这个动作。可用：volumeup volumedown muteon muteoff minimize maximize restore "
                                      "nexttab previoustab newtab refresh back forward zoomin zoomout zoomreset fullscreen mediaplay mediapause"}
    res = do(plan)
    res["plan"] = plan
    res["reply"] = reply_for(plan, res)
    return res


if __name__ == "__main__":  # 手动试：python laap_dive_actions.py "把音量调大一点"
    arg = " ".join(sys.argv[1:]) or "把音量调大一点"
    print(json.dumps(run(arg), ensure_ascii=False))
