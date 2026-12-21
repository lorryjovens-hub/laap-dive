# -*- coding: utf-8 -*-
"""本机输入层（零依赖，ctypes → user32）：给小智桥不在时兜底。

之前 click / type_text / press_keys 全走小智桥（:18901 → windows-mcp）。独立安装包里没有桥，
于是「点一下」「打一段字」永远不会发生。这里补上本地那只手：

    click(x, y, button)          移动 + 按键（user32.SetCursorPos + mouse_event）
    type_text(text)              SendInput 逐字 Unicode（不怕输入法）
    press_shortcut("ctrl+s")     keybd_event 组合键
    uia_find(query)              PowerShell UIAutomation（scripts/uia-find.ps1，来自 DeepDive MIT）找元素→坐标
    highlight(text)              找到 → 截屏画框 → 存图（给界面看）

纪律：每一步失败都返回 (ok, detail)，不静默。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "scripts"
SHOT_DIR = Path(os.environ.get("LAAP_DIVE_SHOT_DIR") or (HERE / "_state" / "dive-shots"))

# 非 Windows（比如 CI 跑在 ubuntu）上 windll 不存在 —— 导入不能挂，调函数时再说
user32 = getattr(ctypes, "windll", None).user32 if hasattr(ctypes, "windll") else None

# ── VK 码表 ────────────────────────────────────────────────────────────────
VK = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "meta": 0x5B,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "capslock": 0x14, "printscreen": 0x2C,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC,
    ".": 0xBE, "/": 0xBF, "`": 0xC0,
}
for _i in range(1, 13):
    VK[f"f{_i}"] = 0x6F + _i  # F1=0x70 .. F12=0x7B


def _vk(name: str) -> int:
    n = str(name or "").strip().lower()
    if n in VK:
        return VK[n]
    if len(n) == 1:
        return ord(n.upper())
    raise ValueError(f"不认识的键: {name!r}")


# ── SendInput（Unicode 打字）───────────────────────────────────────────────
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _send_unicode_char(ch: str) -> bool:
    """SendInput 一个 Unicode 字符（按下+抬起）。代理对（emoji）按 UTF-16 拆成两个码元。"""
    data = ch.encode("utf-16-le")
    for i in range(0, len(data), 2):
        code = int.from_bytes(data[i:i + 2], "little")
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = _INPUT(type=INPUT_KEYBOARD)
            inp.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=None)
            n = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
            if n != 1:
                return False
    return True


def type_text(text: str, delay: float = 0.012, limit: int = 1500) -> tuple[bool, str]:
    """把 text 打到当前焦点窗口（Unicode，不经剪贴板）。"""
    s = str(text or "")
    if not s:
        return False, "空文本"
    if len(s) > limit:
        return False, f"一次最多打 {limit} 字（给了 {len(s)}）"
    ok_n = 0
    for ch in s:
        if not _send_unicode_char(ch):
            return False, f"SendInput 失败（打了 {ok_n}/{len(s)} 字）"
        ok_n += 1
        if delay:
            time.sleep(delay)
    return True, f"打了 {ok_n} 字"


def press_shortcut(shortcut: str) -> tuple[bool, str]:
    """组合键：'ctrl+s' / 'alt+tab' / 'win+d' / 'f5' / 'enter'。"""
    parts = [p for p in str(shortcut or "").strip().split("+") if p.strip()]
    if not parts:
        return False, "空的快捷键"
    try:
        codes = [_vk(p) for p in parts]
    except ValueError as exc:
        return False, str(exc)
    try:
        for c in codes:
            user32.keybd_event(c, 0, 0, 0)
            time.sleep(0.012)
        for c in reversed(codes):
            user32.keybd_event(c, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.012)
        return True, "按了 " + "+".join(parts)
    except Exception as exc:  # noqa: BLE001
        return False, f"keybd_event 失败：{type(exc).__name__}: {exc}"


def move(x: int, y: int) -> tuple[bool, str]:
    try:
        user32.SetCursorPos(int(x), int(y))
        return True, f"移到 ({x}, {y})"
    except Exception as exc:  # noqa: BLE001
        return False, f"SetCursorPos 失败：{exc}"


_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def click(x: int, y: int, button: str = "left", double: bool = False) -> tuple[bool, str]:
    btn = str(button or "left").lower()
    if btn not in _BUTTONS:
        return False, f"不认识的键位: {button}"
    down, up = _BUTTONS[btn]
    try:
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.03)
        for _ in range(2 if double else 1):
            user32.mouse_event(down, 0, 0, 0, 0)
            time.sleep(0.02)
            user32.mouse_event(up, 0, 0, 0, 0)
            time.sleep(0.06)
        return True, f"点了 ({x}, {y}) {btn}"
    except Exception as exc:  # noqa: BLE001
        return False, f"mouse_event 失败：{exc}"


# ── UIA 找元素（DeepDive 的 uia-find.ps1）────────────────────────────────────
def uia_find(query: str, timeout: float = 12.0) -> dict:
    """在前台窗口的 UIA 树里按名字找可点元素 → {ok, items:[{text,box,center,score}]}。"""
    script = SCRIPTS / "uia-find.ps1"
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "空查询", "items": []}
    if not script.exists():
        return {"ok": False, "error": "没有 scripts/uia-find.ps1", "items": []}
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-Query", q],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (r.stdout or "").strip()
        if not out:
            return {"ok": False, "error": (r.stderr or "UIA 没输出").strip()[:200], "items": []}
        d = json.loads(out.splitlines()[-1])
        return {"ok": bool(d.get("ok")), "items": d.get("items") or [], "screen": d.get("screen"),
                "error": d.get("error") or ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "items": []}


def highlight(text: str) -> dict:
    """找文字/按钮 → 截屏画蓝框 → 存图。返回 {ok, path, center, label}。"""
    q = str(text or "").strip()
    if not q:
        return {"ok": False, "error": "要找什么？"}
    found = uia_find(q)
    items = found.get("items") or []
    if not found.get("ok") or not items:
        return {"ok": False, "error": found.get("error") or f"屏幕上看不到「{q}」", "items": []}
    it = items[0]
    cx, cy = it.get("center") or [0, 0]
    box = it.get("box") or []
    label = str(it.get("text") or q)
    path = ""
    try:
        from PIL import Image, ImageDraw  # noqa: PLC0415
        from PIL import ImageGrab  # noqa: PLC0415

        img = ImageGrab.grab().convert("RGB")
        dr = ImageDraw.Draw(img)
        xs = [p[0] for p in box] or [cx - 20, cx + 20]
        ys = [p[1] for p in box] or [cy - 12, cy + 12]
        x0, y0, x1, y1 = min(xs) - 4, min(ys) - 4, max(xs) + 4, max(ys) + 4
        for k in range(3):  # 粗一点的框
            dr.rectangle([x0 - k, y0 - k, x1 + k, y1 + k], outline=(70, 160, 255))
        try:
            from PIL import ImageFont  # noqa: PLC0415
            f = ImageFont.truetype("msyh.ttc", 20)
        except Exception:  # noqa: BLE001
            f = None
        dr.rectangle([x0, max(0, y0 - 30), x0 + 360, max(0, y0 - 4)], fill=(10, 14, 24))
        dr.text((x0 + 4, max(0, y0 - 32)), f"高亮: {label[:24]}", fill=(120, 200, 255), font=f)
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        p = SHOT_DIR / f"highlight-{time.strftime('%Y%m%d-%H%M%S')}.png"
        img.save(p)
        path = str(p)
    except Exception as exc:  # noqa: BLE001
        path = ""
        err = f"{type(exc).__name__}: {exc}"
        return {"ok": True, "label": label, "center": [cx, cy], "box": box, "path": "",
                "error": f"找到了但画图失败：{err}"}
    return {"ok": True, "label": label, "center": [cx, cy], "box": box, "path": path}


if __name__ == "__main__":
    import sys

    what = " ".join(sys.argv[1:]) or "hello"
    print(json.dumps(highlight(what), ensure_ascii=False))
