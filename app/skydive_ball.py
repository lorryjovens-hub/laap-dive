# -*- coding: utf-8 -*-
"""LAAP-dive 桌面悬浮球（Aris 的球）—— WPF + WebView2 真透明窗口。

为什么从 pywebview 换成 WPF：
  pywebview 在 Windows 走 WinForms，它的 WebView2 控件不支持 DefaultBackgroundColor 的 alpha
  （设 Color.Transparent 也会露出一块 240 灰 / 只能铺一层深色渐变）→ 屏幕上就是一个方块，
  「悬浮球」变成了一个贴在桌面上的深色窗口。
  WPF 的 AllowsTransparency=True + WebView2(WPF) 的 DefaultBackgroundColor=Transparent 是真透明：
  页面不铺底色时，球和面板之外直接看见桌面。2026-12-22 实测确认。

页面来自 127.0.0.1:8812（web/ 静态服），连 127.0.0.1:8814（LAAP-dive 网关）。

页面 ↔ Python 的桥（页面里 window.pywebview.api.* —— 和 pywebview 同一个形状，前端零改动）：
  这个文件用 WebView2 的 WebMessage 自己实现了一份：
    drag_move(dx, dy)   拖动：按增量改窗口 Left/Top（dx/dy 是 CSS px = DIP，与 WPF 同单位，1:1 跟手）
    drag_end()          拖完：位置存盘
    set_panel(open, wide) 摊开/收起：开 = 430×700（宽 = 设置页 600×860），收 = 220×220，右下角不动
    quit()              设置页的「退出」：关窗口（launcher 看到球退出 → 把网关一起收走）

用法：
  pythonw D:/LAAP/laap-dive/app/skydive_ball.py
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import traceback
from pathlib import Path

URL = "http://127.0.0.1:8812/skydive-ball.html"
# WebView2 有磁盘缓存：同一个 URL 会拿上次的 html（里面引用的还是旧 js 文件名）→
# 更新后看到的还是旧界面。启动时带个时间戳查询串，强制拿新的。
URL = URL + "?v=" + str(int(__import__("time").time()))

# 本地令牌：控制口 8815 / 网关 8814 要令牌（防浏览器里别的网页来调）。窗口打开时把它带在 URL 上，
# 页面自己从 location.search 拿（之后每个 fetch 带 X-Dive-Token，WS 带 ?token=）。
try:
    _app_dir = str(Path(__file__).resolve().parent)
    if _app_dir not in sys.path:
        sys.path.insert(0, _app_dir)
    import laap_dive_auth as _AUTH  # noqa: PLC0415
    URL = URL + "&token=" + _AUTH.ensure_token()
except Exception:  # noqa: BLE001
    pass
W, H = 430, 700        # 展开（聊天框 + 球）
SET_W, SET_H = 600, 860  # 设置页：整个窗口变宽变高（苹果味的大面板）
BALL = 220             # 收起（只有球）

HERE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
STATE_FILE = STATE_DIR / "skydive-ball-window.json"
WV2_DIR = HERE / "vendor" / "wv2"          # Microsoft.Web.WebView2.{Core,Wpf}.dll + WebView2Loader.dll

# 页面注入：把 window.pywebview.api 做成 WebMessage 的皮（前端 windowSurface 检测也靠它）
SHIM_JS = r"""
(function () {
  if (window.__laapDiveBridge) return;
  window.__laapDiveBridge = true;
  var post = function (m) { try { window.chrome.webview.postMessage(m); } catch (e) {} };
  window.pywebview = window.pywebview || {};
  window.pywebview.platform = "laap-wpf";
  window.pywebview.api = {
    drag_move: function (dx, dy) { post({ t: "drag_move", dx: dx, dy: dy }); },
    drag_end: function () { post({ t: "drag_end" }); },
    set_panel: function (open, wide) { post({ t: "set_panel", open: !!open, wide: !!wide }); },
    quit: function () { post({ t: "quit" }); }
  };
  // 可点区域掩模：分层窗口按 alpha 做命中测试，alpha=0 = 鼠标穿过去。
  // 把「面板/设置/日历/球」的矩形报给 python，它在那里铺 alpha=1/255 → 那些地方才接得到鼠标。
  var lastMask = "";
  setInterval(function () {
    try {
      var els = document.querySelectorAll(".skc-panel,.skc-settings,.skc-cal,.skc-orb");
      var out = [];
      for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 0.5 && r.height > 0.5) out.push([Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]);
      }
      var s = JSON.stringify(out);
      if (s !== lastMask) { lastMask = s; post({ t: "mask", rects: out }); }
    } catch (e) {}
  }, 300);
})();
"""

FULL = {
    "PresentationFramework": "PresentationFramework, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",
    "PresentationCore": "PresentationCore, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",
    "WindowsBase": "WindowsBase, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",
    "System.Xaml": "System.Xaml, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089",
}


def _log(msg: str) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / "ball.log", "a", encoding="utf-8") as f:
            import time
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


class BallWindow:
    """窗口状态 + 位置存盘（WPF 的 Left/Top/Width/Height 都是 DIP）。"""

    def __init__(self) -> None:
        self.win = None
        self.st = {"x": 0.0, "y": 0.0, "w": float(W), "h": float(H), "big": True, "wide": False}

    def area(self):
        from System.Windows import SystemParameters  # noqa: PLC0415
        r = SystemParameters.WorkArea
        return float(r.Left), float(r.Top), float(r.Width), float(r.Height)

    def clamp(self) -> None:
        ax, ay, aw, ah = self.area()
        # 整个窗口必须落在工作区内。以前只留 120px/80px 的“露边” —— 上次收成 220 的小球时
        # 存的坐标，下次启动按 430×700 展开就把球顶到屏幕下面去了（2026-12-29 语音球看不见）。
        w = float(self.st.get("w") or W)
        h = float(self.st.get("h") or H)
        self.st["x"] = max(ax, min(self.st["x"], ax + aw - w))
        self.st["y"] = max(ay, min(self.st["y"], ay + ah - h))

    def load(self) -> None:
        ax, ay, aw, ah = self.area()
        self.st["x"] = ax + aw - W - 24.0
        self.st["y"] = ay + ah - H - 24.0
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.st["x"] = float(d["x"])
            self.st["y"] = float(d["y"])
        except Exception:  # noqa: BLE001
            pass
        self.clamp()

    def save(self) -> None:
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(
                json.dumps({"x": round(self.st["x"], 1), "y": round(self.st["y"], 1)}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            pass

    # ── 下面三个都在 UI 线程（WebMessageReceived 回调就在 UI 线程） ──
    def set_mask(self, rects) -> None:
        """页面报来的「可点区域」→ 铺 alpha=1/255 的矩形。

        分层窗口按 alpha 做命中测试：整窗透明（alpha=0）= 鼠标穿过去，WebView2 收不到点击；
        整窗 alpha=1 = 连透明空白区也把鼠标抢走（点不到背后的应用）。
        所以只把这些 rect（面板/设置/球）铺上半透明的 alpha，其他地方保持 0。
        """
        if getattr(self, "mask_canvas", None) is None:
            return
        sig = json.dumps(rects)
        if sig == getattr(self, "_mask_sig", None):
            return
        self._mask_sig = sig
        _log(f"mask {sig}")
        try:
            ch = self.mask_canvas.Children
            ch.Clear()
            for r in rects or []:
                try:
                    x, y, w, h = (float(v) for v in r[:4])
                except Exception:  # noqa: BLE001
                    continue
                if w <= 0 or h <= 0:
                    continue
                rect = self.rect_cls()
                rect.Width = w
                rect.Height = h
                rect.Fill = self.brush
                rect.IsHitTestVisible = False
                self.canvas_cls.SetLeft(rect, x)
                self.canvas_cls.SetTop(rect, y)
                ch.Add(rect)
        except Exception:  # noqa: BLE001
            _log("set_mask fail: " + traceback.format_exc().splitlines()[-1])

    def move_by(self, dx: float, dy: float) -> None:
        self.st["x"] += dx
        self.st["y"] += dy
        self.clamp()
        if self.win is not None:
            self.win.Left = self.st["x"]
            self.win.Top = self.st["y"]

    def set_big(self, big: bool, wide: bool = False) -> None:
        b = bool(big)
        wd = b and bool(wide)
        if b == self.st["big"] and wd == bool(self.st.get("wide", False)):
            return
        if wd:
            nw, nh = SET_W, SET_H
            try:  # 屏幕不够高就缩到工作区内
                _, _, _, ah = self.area()
                nh = int(min(nh, max(360.0, ah - 8.0)))
            except Exception:  # noqa: BLE001
                pass
        elif b:
            nw, nh = W, H
        else:
            nw, nh = BALL, BALL
        # 右下角不动：向右下长大 / 向左上收起
        self.st["x"] += self.st["w"] - nw
        self.st["y"] += self.st["h"] - nh
        self.st["w"], self.st["h"] = float(nw), float(nh)
        self.st["big"] = b
        self.st["wide"] = wd
        self.clamp()
        if self.win is not None:
            self.win.Width = nw
            self.win.Height = nh
            self.win.Left = self.st["x"]
            self.win.Top = self.st["y"]
        self.save()


def _hook_stdio() -> None:
    """pythonw 下 sys.stdout / sys.stderr 是 None，异常打印全丢（之前「窗口透明一片空白」就是这么瞎的）。"""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        f = open(STATE_DIR / "ball.err.log", "a", encoding="utf-8", buffering=1)
        if sys.stderr is None:
            sys.stderr = f
        if sys.stdout is None:
            sys.stdout = f
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    _hook_stdio()
    import urllib.request
    try:
        urllib.request.urlopen(URL, timeout=2).read(1)
    except Exception as exc:  # noqa: BLE001  静态服务没开时直接说清楚
        print(f"静态服务不在 {URL}: {exc}")
        return 2

    for dll in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.Wpf.dll"):
        if not (WV2_DIR / dll).exists():
            print(f"缺 {WV2_DIR / dll}")
            return 3

    b = BallWindow()
    box = {"err": None}

    def run_ui() -> None:
        try:
            # WPF 必须 STA：这个线程自己调 CoInitializeEx(COINIT_APARTMENTTHREADED)
            hr = ctypes.windll.ole32.CoInitializeEx(None, 2)
            _log(f"CoInitializeEx -> {hex(hr & 0xFFFFFFFF)}")

            import clr  # noqa: PLC0415
            for _name, full in FULL.items():
                clr.AddReference(full)
            clr.AddReference(str(WV2_DIR / "Microsoft.Web.WebView2.Core.dll"))
            clr.AddReference(str(WV2_DIR / "Microsoft.Web.WebView2.Wpf.dll"))

            from System import Uri  # noqa: PLC0415
            from System.Windows import Application, ResizeMode, Window, WindowStyle  # noqa: PLC0415
            from System.Windows.Media import Brushes  # noqa: PLC0415
            import System.Drawing as SD  # noqa: PLC0415
            import Microsoft.Web.WebView2.Wpf as WV2Wpf  # noqa: PLC0415

            b.load()

            win = Window()
            win.WindowStyle = getattr(WindowStyle, "None")
            win.AllowsTransparency = True
            win.Background = Brushes.Transparent
            win.Topmost = True
            win.ShowInTaskbar = False
            win.ResizeMode = getattr(ResizeMode, "NoResize")
            win.Width = b.st["w"]
            win.Height = b.st["h"]
            win.Left = b.st["x"]
            win.Top = b.st["y"]
            b.win = win
            try:  # 窗口/任务栏图标 = 桌面 logo（web/laap-icon.ico）
                from System.Windows.Media.Imaging import BitmapFrame  # noqa: PLC0415
                _ico = HERE.parent / "web" / "laap-icon.ico"
                if _ico.exists():
                    win.Icon = BitmapFrame.Create(Uri(_ico.as_uri()))
            except Exception:  # noqa: BLE001
                traceback.print_exc()

            wv = WV2Wpf.WebView2()
            try:
                cp = WV2Wpf.CoreWebView2CreationProperties()
                cp.UserDataFolder = str(STATE_DIR / "skydive-ball-webview")
                extra = "--use-fake-ui-for-media-stream --autoplay-policy=no-user-gesture-required"
                dbg = (os.environ.get("LAAP_DIVE_DEBUG_PORT") or "").strip()
                if dbg.isdigit():
                    extra += f" --remote-debugging-port={dbg}"
                cp.AdditionalBrowserArguments = extra
                wv.CreationProperties = cp
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            wv.DefaultBackgroundColor = SD.Color.Transparent

            # 分层窗口的命中测试按 alpha：alpha=0 的地方鼠标直接穿到背后。
            # 所以不能让整窗都 alpha=1（那样透明空白区也会抦住鼠标，点不到背后的应用），
            # 改成「只有真有内容的地方（面板/球）才铺一层 alpha=1/255」——由页面报 rect（t:"mask"）。
            try:
                from System.Windows.Controls import Canvas, Grid  # noqa: PLC0415
                from System.Windows.Media import Color as WColor, SolidColorBrush  # noqa: PLC0415
                from System.Windows.Shapes import Rectangle  # noqa: PLC0415

                grid = Grid()
                mask = Canvas()
                mask.IsHitTestVisible = False
                grid.Children.Add(mask)
                grid.Children.Add(wv)
                win.Content = grid
                b.mask_canvas = mask
                b.brush = SolidColorBrush(WColor.FromArgb(1, 0, 0, 0))
                b.rect_cls = Rectangle
                b.canvas_cls = Canvas
                b._mask_sig = ""
            except Exception:  # noqa: BLE001
                _log("mask init fail: " + traceback.format_exc().splitlines()[-1])
                win.Content = wv

            def on_init(sender, args):  # noqa: ANN001
                try:
                    if not args.IsSuccess:
                        _log(f"init fail: {args.InitializationException}")
                        return
                    core = wv.CoreWebView2
                    core.WebMessageReceived += on_msg
                    core.PermissionRequested += on_perm
                    try:
                        s = core.Settings
                        s.AreDefaultContextMenusEnabled = False
                        s.IsStatusBarEnabled = False
                        s.AreDevToolsEnabled = bool(dbg.isdigit())
                        s.IsZoomControlEnabled = False
                        s.AreBrowserAcceleratorKeysEnabled = False
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
                    core.AddScriptToExecuteOnDocumentCreatedAsync(SHIM_JS)
                    core.Navigate(URL)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()

            def on_perm(sender, e):  # noqa: ANN001
                try:
                    if "microphone" in str(e.PermissionKind).lower() or "camera" in str(e.PermissionKind).lower():
                        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState  # noqa: PLC0415
                        e.State = CoreWebView2PermissionState.Allow
                except Exception:  # noqa: BLE001
                    pass

            def on_msg(sender, args):  # noqa: ANN001
                try:
                    raw = args.WebMessageAsJson
                    if not raw:
                        return
                    m = json.loads(raw)
                    t = m.get("t")
                    if t == "drag_move":
                        b.move_by(float(m.get("dx") or 0), float(m.get("dy") or 0))
                    elif t == "drag_end":
                        b.save()
                    elif t == "set_panel":
                        b.set_big(bool(m.get("open")), bool(m.get("wide")))
                    elif t == "quit":
                        b.save()
                        win.Close()
                    elif t == "mask":
                        b.set_mask(m.get("rects") or [])
                except Exception:  # noqa: BLE001
                    traceback.print_exc()

            wv.CoreWebView2InitializationCompleted += on_init

            def on_loaded(sender, e):  # noqa: ANN001
                # EnsureCoreWebView2Async 要求控件已在视觉树里（窗口 Show 之后）；
                # 之前在 Run() 之前调 —— 静默无效：没有异常、没有子进程。
                try:
                    _log("webview loaded → EnsureCoreWebView2Async")
                    wv.EnsureCoreWebView2Async(None)
                except Exception:  # noqa: BLE001
                    _log(traceback.format_exc())

            wv.Loaded += on_loaded

            # 诊断：WPF 层到底能不能收到鼠标（AllowsTransparency 窗口 + WebView2 是输入雷区）。
            _ms = {"n": 0}

            def wpf_mouse(sender, e):  # noqa: ANN001
                try:
                    _ms["n"] += 1
                    if _ms["n"] < 25:
                        p = e.GetPosition(win)
                        _log(f"wpf mouse {type(e).__name__} {p.X:.0f},{p.Y:.0f}")
                except Exception:  # noqa: BLE001
                    pass

            try:
                win.PreviewMouseDown += wpf_mouse
                win.PreviewMouseMove += wpf_mouse
                win.PreviewMouseUp += wpf_mouse
                win.PreviewMouseWheel += wpf_mouse
            except Exception:  # noqa: BLE001
                _log("hook mouse fail: " + traceback.format_exc().splitlines()[-1])
            try:
                win.Closed += lambda s, e: b.save()
            except Exception:  # noqa: BLE001
                pass

            _log("wpf window up")
            app = Application()
            app.Run(win)
        except Exception:  # noqa: BLE001
            box["err"] = traceback.format_exc()
            _log(box["err"])

    t = threading.Thread(target=run_ui, name="laap-wpf-ui")
    t.start()
    t.join()
    if box["err"]:
        print(box["err"])
        return 1
    b.save()
    _log("wpf window closed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
