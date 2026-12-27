# -*- coding: utf-8 -*-
"""LAAP-dive 的「无边框舞台」——在屏幕上直接放一张图 / 一段视频 / 一段录音。

为什么单独一个窗口：对话框（430×700 的悬浮球窗）里能显示媒体，但那是「在盒子里看」；
舞台是**没有标题栏、没有边框、圆角带柔影**的浮层，直接压在桌面上：
  放一张图 → 缩到 760 长边（可调），圆角、柔影、真透明背景，鼠标拖哪走哪；
  放一段视频 → MediaElement 播放，双击 / Esc 消失；
  放一段录音 → 收成一条小胶囊，边播边显示。

实现：skydive_stage_win.py（WPF + pythonnet，CoInitializeEx(STA)），本文件是它的控制端。
控制方式是一个命令文件（_state/dive-stage.json），窗口进程 180ms 轮询 seq：
    {"seq": 7, "cmd": "show", "kind": "image", "path": "...", "title": "…", "size": 760}
    {"seq": 8, "cmd": "hide"}
窗口自己管拖拽位置（dive-stage-pos.json）；进程不在就按需拉起（按需 = 播放时才起，平时零开销）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
STAGE_FILE = Path(os.environ.get("LAAP_DIVE_STAGE_FILE") or (STATE / "dive-stage.json"))
PID_FILE = STATE / "dive-stage.pid"
LOG_FILE = STATE / "stage.log"
UI_SCRIPT = HERE / "skydive_stage_win.py"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi", ".wmv"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac"}

NO_WINDOW = 0x08000000


def _log(msg: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def kind_of(path: str) -> str:
    ext = Path(str(path or "")).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    return ""


def _read() -> Dict[str, Any]:
    try:
        return json.loads(STAGE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _write(d: Dict[str, Any]) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STAGE_FILE)


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        import ctypes  # noqa: PLC0415
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259
    except Exception:  # noqa: BLE001
        return False


def _pid() -> int:
    try:
        return int(json.loads(PID_FILE.read_text(encoding="utf-8")).get("pid") or 0)
    except Exception:  # noqa: BLE001
        return 0


def alive() -> bool:
    return _pid_alive(_pid())


def _spawn() -> None:
    if alive():
        return
    try:
        py = sys.executable or ""
        pw = Path(py).with_name("pythonw.exe")
        exe = str(pw if pw.exists() else py)
        p = subprocess.Popen([exe, str(UI_SCRIPT)], cwd=str(HERE.parent),
                             creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            PID_FILE.write_text(json.dumps({"pid": p.pid, "ts": time.time()}), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        _log(f"spawn stage pid={p.pid}")
    except Exception as exc:  # noqa: BLE001
        _log(f"spawn fail: {type(exc).__name__}: {exc}")


def _stage_cfg() -> Dict[str, Any]:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return dict(S.load().get("stage") or {})
    except Exception:  # noqa: BLE001
        return {}


def status() -> Dict[str, Any]:
    st = _read()
    return {"ok": True, "alive": alive(), "pid": _pid(), "seq": st.get("seq"), "cmd": st.get("cmd"),
            "kind": st.get("kind"), "path": st.get("path"), "title": st.get("title")}


def show(path: str, kind: str = "", title: str = "", size: int = 0, topmost: Optional[bool] = None,
         autoplay: Optional[bool] = None) -> Dict[str, Any]:
    """上屏：把图/视频/录音放到无边框浮层上。返回 {"ok", "seq", "kind"}。"""
    p = str(path or "").strip()
    if not p or not Path(p).exists():
        return {"ok": False, "error": "文件不存在：" + p[:120]}
    k = str(kind or "").strip().lower() or kind_of(p)
    if k not in ("image", "video", "audio"):
        return {"ok": False, "error": "只认图片/视频/音频（不认这个扩展名）：" + Path(p).suffix}
    cfg = _stage_cfg()
    cur = _read()
    seq = int(cur.get("seq") or 0) + 1
    d = {"seq": seq, "cmd": "show", "kind": k, "path": p, "title": str(title or Path(p).name)[:80],
         "size": int(size or cfg.get("size") or 760), "radius": int(cfg.get("radius") or 18),
         "topmost": bool(cfg.get("topmost", True) if topmost is None else topmost),
         "autoplay": bool(True if autoplay is None else autoplay), "ts": time.time()}
    _write(d)
    _spawn()
    return {"ok": True, "seq": seq, "kind": k, "path": p}


def hide() -> Dict[str, Any]:
    cur = _read()
    seq = int(cur.get("seq") or 0) + 1
    _write({"seq": seq, "cmd": "hide", "ts": time.time()})
    return {"ok": True, "seq": seq}


def quit_stage() -> Dict[str, Any]:
    cur = _read()
    seq = int(cur.get("seq") or 0) + 1
    _write({"seq": seq, "cmd": "quit", "ts": time.time()})
    return {"ok": True, "seq": seq}


if __name__ == "__main__":
    ap = sys.argv[1:]
    if ap and ap[0] == "show" and len(ap) > 1:
        print(json.dumps(show(ap[1], ap[2] if len(ap) > 2 else ""), ensure_ascii=False))
    elif ap and ap[0] == "hide":
        print(json.dumps(hide(), ensure_ascii=False))
    else:
        print(json.dumps(status(), ensure_ascii=False))
