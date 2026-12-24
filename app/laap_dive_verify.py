# -*- coding: utf-8 -*-
"""「到底成了没」——便宜的断言验证器（Goal → Assert → Act → Verify 的那一段 Verify）。

模型做完一串动作，以前只能自说「好了」；实际成没成它并不知道（实测：字打到别处了它还报「打好了」）。
这里给一个**千毫秒级**的事实判据，不用叫视觉模型：
    window      任何一个可见窗口的标题里有它
    foreground  前台窗口标题里有它
    text        当前屏幕 token 文本（含前台窗口 UIA 要素）里有它
    app         前台应用名里有它（screen token 的 app= 字段）
    changed     屏幕指纹跟 before 比变了 / 没变（changed=False 表没变）
    vs 组合时：全部成立才算成立（AND）

用法：
    before = laap_dive_verify.state()
    ... 动作 ...
    laap_dive_verify.wait_for({"window": "Notepad"}, timeout_s=4, before=before)
"""
from __future__ import annotations

import ctypes
import time
from typing import Any, Dict, List, Optional


def _user32():
    return ctypes.windll.user32


def _title_of(hwnd) -> str:
    u = _user32()
    n = u.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value or ""


def window_titles() -> List[str]:
    """所有可见的顶层窗口标题。"""
    out: List[str] = []
    try:
        from ctypes import wintypes as wt  # noqa: PLC0415

        u = _user32()

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def _cb(hwnd, _lp):
            if u.IsWindowVisible(hwnd):
                t = _title_of(hwnd)
                if t:
                    out.append(t)
            return True

        u.EnumWindows(_cb, 0)
    except Exception:  # noqa: BLE001
        pass
    return out


def foreground_title() -> str:
    try:
        u = _user32()
        return _title_of(u.GetForegroundWindow())
    except Exception:  # noqa: BLE001
        return ""


def _tokens_now() -> Dict[str, Any]:
    try:
        import laap_dive_screentok as ST  # noqa: PLC0415
        return ST.compile_tokens(deep=False) or {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "tokens": "", "error": f"{type(exc).__name__}: {exc}"}


def state() -> Dict[str, Any]:
    """此刻的屏幕事实（给 expect 做比较基准 + 给 check 用）。"""
    tk = _tokens_now()
    tokens = str(tk.get("tokens") or "")
    app = ""
    for line in tokens.splitlines():
        if "app=" in line:
            app = line.split("app=", 1)[1].split(" ")[0].strip()
            break
    return {
        "fg": foreground_title(),
        "windows": window_titles(),
        "hash": str(tk.get("hash") or ""),
        "app": app,
        "tokens": tokens,
        "ts": time.time(),
    }


def _as_expect(expect) -> Dict[str, Any]:
    """expect 可以是 dict / JSON 文本 / 一句话（当 window 模糊找）。"""
    if isinstance(expect, dict):
        return dict(expect)
    if isinstance(expect, str):
        s = expect.strip()
        if not s:
            return {}
        if s.startswith("{"):
            try:
                import json as _j  # noqa: PLC0415
                d = _j.loads(s)
                return d if isinstance(d, dict) else {}
            except Exception:  # noqa: BLE001
                return {}
        # 一句话：当成文本/窗口子串
        return {"text": s}
    return {}


def check(expect, before: Optional[Dict[str, Any]] = None, now: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """expect 是否成立。返回 {ok, why}。"""
    exp = _as_expect(expect)
    if not exp:
        return {"ok": True, "why": "没写 expect（不判）"}
    st = now
    if st is None:
        # 按需取：只要 window/foreground 就不必去编译屏幕 token（那一步要 0.3~3s）
        st = {}
        if any(k in exp for k in ("window", "not_window", "foreground")):
            st["windows"] = window_titles()
            st["fg"] = foreground_title()
        if any(k in exp for k in ("text", "app", "changed")):
            tk = _tokens_now()
            st["tokens"] = str(tk.get("tokens") or "")
            st["hash"] = str(tk.get("hash") or "")
            app = ""
            for line in st["tokens"].splitlines():
                if "app=" in line:
                    app = line.split("app=", 1)[1].split(" ")[0].strip()
                    break
            st["app"] = app
    bad: List[str] = []
    good: List[str] = []
    wins_l = [w.lower() for w in (st.get("windows") or [])]
    fg = str(st.get("fg") or "").lower()
    tokens = str(st.get("tokens") or "").lower()
    app = str(st.get("app") or "").lower()

    if "window" in exp:
        q = str(exp["window"]).lower()
        hit = any(q in w for w in wins_l)
        (good if hit else bad).append(f"窗口「{exp['window']}」{'在' if hit else '不在'}")
    if "not_window" in exp:
        q = str(exp["not_window"]).lower()
        hit = any(q in w for w in wins_l)
        (bad if hit else good).append(f"窗口「{exp['not_window']}」{'还在' if hit else '不在（好）'}")
    if "foreground" in exp:
        q = str(exp["foreground"]).lower()
        hit = q in fg
        (good if hit else bad).append(f"前台是「{exp['foreground']}」{'✓' if hit else '✗（实际：' + st.get('fg', '')[:40] + '）'}")
    if "text" in exp:
        q = str(exp["text"]).lower()
        hit = q in tokens
        (good if hit else bad).append(f"屏幕文本含「{exp['text']}」{'✓' if hit else '✗'}")
    if "app" in exp:
        q = str(exp["app"]).lower()
        hit = q in app
        (good if hit else bad).append(f"前台应用是「{exp['app']}」{'✓' if hit else '✗（实际：' + app + '）'}")
    if "changed" in exp and before is not None:
        want = bool(exp["changed"])
        diff = str(before.get("hash") or "") != str(st.get("hash") or "")
        hit = diff == want
        (good if hit else bad).append("屏幕" + ("变了" if diff else "没变") + ("✓" if hit else "✗"))
    ok = not bad
    why = "；".join(good + bad) if (good or bad) else "expect 没写可判的字段（window/foreground/text/app/changed）"
    return {"ok": ok, "why": why}


def wait_for(expect, timeout_s: float = 4.0, poll: float = 0.4,
             before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """等 expect 成立（动作刚做完界面要时间才变）。超时给最后一次的判词。"""
    exp = _as_expect(expect)
    if not exp:
        return {"ok": True, "why": "没写 expect（不判）"}
    deadline = time.time() + max(0.0, float(timeout_s))
    last: Dict[str, Any] = {"ok": False, "why": "没来得及判"}
    while True:
        last = check(exp, before=before)
        if last["ok"]:
            return last
        if time.time() >= deadline:
            return last
        time.sleep(max(0.05, poll))
