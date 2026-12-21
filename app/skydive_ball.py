# -*- coding: utf-8 -*-
"""LAAP-dive 桌面悬浮球（Aris 的球）。

pywebview + EdgeChromium：无边框 / 置顶 / 透明 / 可拖 / 展开收起会自动改窗口大小。
页面来自 127.0.0.1:8812（_scratch/skydive-chat-demo-dist 的静态服务，由 skydive_stack.py 拉起）。
页面会连 127.0.0.1:8814（LAAP-dive 网关 → Seeduplex 全双工语音 + FC 工具）。

暴露给页面的 js api（页面在 window.pywebview.api 里调）：
  drag_move(dx, dy)   拖动：按增量移动窗口（页面用 pointer 的 screenX/screenY 算增量）
  drag_end()          拖完：把位置存盘
  set_panel(open)     展开/收起：开 = 430×700，收 = 220×220；锚右下角不动

两个 WebView2 参数必须改 pywebview 的 platform 层才能带上（环境变量推不进去）：
  --use-fake-ui-for-media-stream        麦克风权限自动允许（不弹「允许使用麦克风」）
  --autoplay-policy=no-user-gesture-required  无手势也能起播放的 AudioContext

用法：
  D:/LAAP/.venv/Scripts/pythonw.exe D:/LAAP/laap-hardware/skydive_ball.py
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import urllib.request
from pathlib import Path

URL = "http://127.0.0.1:8812/skydive-ball.html"
W, H = 430, 700        # 展开（聊天框 + 球）
BALL = 220             # 收起（只有球：148 + 两侧留白）
STATE_DIR = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (Path(__file__).resolve().parent / "_state"))
STATE_FILE = STATE_DIR / "skydive-ball-window.json"


def _screen_size() -> tuple[int, int]:
    # 故意不调 SetProcessDPIAware：WebView2 在这种进程里按系统缩放渲染，
    # 窗口尺寸与 CSS 像素 1:1，否则 4K + 150% 缩放下页面会被放大 1.5 倍只露出一个角。
    user32 = ctypes.windll.user32
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _clamp(x: int, y: int, w: int, h: int, sw: int, sh: int) -> tuple[int, int]:
    x = max(-w + 120, min(x, sw - 120))  # 至少露出 120px，别拖没了
    y = max(0, min(y, sh - 80))
    return x, y


def _load_state(sw: int, sh: int) -> dict:
    st = {"x": max(0, sw - W - 24), "y": max(0, sh - H - 24), "w": W, "h": H, "open": True}
    try:
        d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        st["x"] = int(d.get("x", st["x"]))
        st["y"] = int(d.get("y", st["y"]))
    except Exception:  # noqa: BLE001
        pass
    st["x"], st["y"] = _clamp(st["x"], st["y"], W, H, sw, sh)
    return st


def _save_state(st: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps({"x": int(st["x"]), "y": int(st["y"])}), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


class DiveApi:
    """js_api：页面通过 window.pywebview.api.xxx 调这里。

    注意：pywebview 会递归遍历这个实例的所有公开属性去找方法（名字不带下划线的都会进），
    所以状态全部加下划线——否则 self.window 会把整棵 WinForms 控件树都爬一遍（实测递归爆栈）。
    """

    def __init__(self, st: dict, sw: int, sh: int) -> None:
        self._st = st
        self._sw = sw
        self._sh = sh
        self._win = None

    def drag_move(self, dx, dy) -> int:
        st = self._st
        nx = int(st["x"] + float(dx))
        ny = int(st["y"] + float(dy))
        nx, ny = _clamp(nx, ny, st["w"], st["h"], self._sw, self._sh)
        st["x"], st["y"] = nx, ny
        try:
            if self._win is not None:
                self._win.move(nx, ny)
        except Exception:  # noqa: BLE001
            pass
        return 1

    def drag_end(self) -> int:
        _save_state(self._st)
        return 1

    def quit(self) -> int:
        """设置页的「退出」：先存窗口位置，再销毁窗口（launcher 看到球退了会把网关一起收走）。"""
        _save_state(self._st)
        try:
            if self._win is not None:
                self._win.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 1

    def set_panel(self, open_flag) -> int:
        st = self._st
        want = bool(open_flag)
        if want == st.get("open"):
            return 0
        st["open"] = want
        nw, nh = (W, H) if want else (BALL, BALL)
        # 右下角不动：向右下长大 / 向左上收起
        st["x"] = st["x"] + st["w"] - nw
        st["y"] = st["y"] + st["h"] - nh
        st["w"], st["h"] = nw, nh
        st["x"], st["y"] = _clamp(st["x"], st["y"], nw, nh, self._sw, self._sh)
        try:
            if self._win is not None:
                self._win.resize(nw, nh)
                self._win.move(st["x"], st["y"])
        except Exception:  # noqa: BLE001
            pass
        _save_state(st)
        return 1


def _patch_webview2(extra: str, debug_port: int | None) -> None:
    """pywebview 自己写死了 WebView2 的 AdditionalBrowserArguments（环境变量推不进去），
    所以要动它的 platform 层：把参数追加到 CreationProperties 上，顺便能开远程调试口。"""
    try:
        import webview.platforms.edgechromium as ec
    except Exception:  # noqa: BLE001
        return
    if debug_port:
        ec.webview_settings = dict(ec.webview_settings, REMOTE_DEBUGGING_PORT=int(debug_port))
    orig = ec.EdgeChrome.__init__

    def init(self, form, window, cache_dir, _orig=orig):
        _orig(self, form, window, cache_dir)
        try:
            props = self.webview.CreationProperties
            props.AdditionalBrowserArguments = ((props.AdditionalBrowserArguments or "") + " " + extra).strip()
            self.webview.CreationProperties = props
        except Exception:  # noqa: BLE001
            pass

    ec.EdgeChrome.__init__ = init


def _patch_mic_permission() -> None:
    """WebView2 里 --use-fake-ui-for-media-stream 不一定管用（权限弹窗走 CoreWebView2.PermissionRequested）。
    在 on_webview_ready 后挂一个处理器：只要是麦克风权限就自动 Allow——内容是我们自己的本地页面。"""
    try:
        import webview.platforms.edgechromium as ec
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return
    orig = ec.EdgeChrome.on_webview_ready

    def ready(self, sender, args):
        orig(self, sender, args)
        try:
            def on_perm(s, e):
                try:
                    if "microphone" in str(e.PermissionKind).lower():
                        e.State = CoreWebView2PermissionState.Allow
                except Exception:  # noqa: BLE001
                    pass

            sender.CoreWebView2.PermissionRequested += on_perm
            self._laap_perm_handler = on_perm  # 保活引用
        except Exception:  # noqa: BLE001
            pass

    ec.EdgeChrome.on_webview_ready = ready


def main() -> int:
    try:
        urllib.request.urlopen(URL, timeout=2).read(1)
    except Exception as exc:  # 静态服务没开时直接说清楚
        print(f"静态服务不在 {URL}: {exc}")
        return 2

    extra = "--use-fake-ui-for-media-stream --autoplay-policy=no-user-gesture-required"
    dbg = (os.environ.get("LAAP_DIVE_DEBUG_PORT") or "").strip()  # 例：9333，用来自查（CDP）
    _patch_webview2(extra, int(dbg) if dbg.isdigit() else None)
    _patch_mic_permission()

    sw, sh = _screen_size()
    st = _load_state(sw, sh)
    api = DiveApi(st, sw, sh)

    import webview

    win = webview.create_window(
        "LAAP-dive · Aris",
        URL,
        width=st["w"],
        height=st["h"],
        x=st["x"],
        y=st["y"],
        frameless=True,
        on_top=True,
        transparent=True,
        easy_drag=False,
        resizable=False,
        text_select=False,
        js_api=api,
    )
    api._win = win
    try:
        win.events.closed += lambda: _save_state(st)
    except Exception:  # noqa: BLE001
        pass
    # private_mode=False：给 WebView2 一个固定的用户资料目录（设置/权限/localStorage 留着，下次不用重新授权）
    webview.start(private_mode=False, storage_path=str(STATE_DIR / "skydive-ball-webview"))
    _save_state(st)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
