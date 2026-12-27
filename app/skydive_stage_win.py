# -*- coding: utf-8 -*-
"""无边框舞台窗口（WPF + pythonnet）——受 laap_dive_stage.py 指挥，不直接被人调。

窗口：WindowStyle=None + AllowsTransparency=True + Topmost + ShowInTaskbar=False
      → 没有标题栏/边框/任务栏按钮，透明处鼠标穿透（整窗只有内容那一块是实心的）。
内容：一个圆角 Border（柔影）+ 里面三选一：Image（图）/ MediaElement（视频）/ 文本胶囊（录音）。

命令文件：_state/dive-stage.json（180ms 轮询 seq 变化）：
  {"seq": N, "cmd": "show"|"hide"|"quit", "kind": "image"|"video"|"audio", "path": "...",
   "title": "", "size": 760, "radius": 18, "topmost": true}
交互：左键拖拽（位置存 dive-stage-pos.json）· 双击 / 右键 / Esc = 收起来。
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
STAGE_FILE = Path(os.environ.get("LAAP_DIVE_STAGE_FILE") or (STATE / "dive-stage.json"))
POS_FILE = STATE / "dive-stage-pos.json"
LOG_FILE = STATE / "stage-ui.log"
PAD = 18          # 窗口给柔影留的边

FULL = {
    "PresentationFramework": "PresentationFramework, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",
    "PresentationCore": "PresentationCore, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",
    "WindowsBase": "WindowsBase, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",
    "System.Xaml": "System.Xaml, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089",
}


def _log(msg: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def _read_state() -> dict:
    try:
        return json.loads(STAGE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _load_pos() -> tuple:
    try:
        d = json.loads(POS_FILE.read_text(encoding="utf-8"))
        return float(d.get("x")), float(d.get("y"))
    except Exception:  # noqa: BLE001
        return (None, None)


def _save_pos(x: float, y: float) -> None:
    try:
        POS_FILE.write_text(json.dumps({"x": round(x, 1), "y": round(y, 1)}), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    ctypes.windll.ole32.CoInitializeEx(None, 2)
    import clr  # noqa: PLC0415
    for _n, full in FULL.items():
        clr.AddReference(full)

    from System import TimeSpan, Uri  # noqa: PLC0415
    from System.Windows import (  # noqa: PLC0415
        Application, CornerRadius, HorizontalAlignment, Rect, ResizeMode, ShutdownMode, Thickness,
        VerticalAlignment, Visibility, Window, WindowStyle,
    )
    from System.Windows.Controls import Border, Grid, Image, MediaElement, MediaState, TextBlock  # noqa: PLC0415
    from System.Windows.Media import (  # noqa: PLC0415
        Brushes, Color, Colors, RectangleGeometry, SolidColorBrush, Stretch,
    )
    from System.Windows.Media.Effects import DropShadowEffect  # noqa: PLC0415
    from System.Windows.Media.Imaging import BitmapCacheOption, BitmapImage  # noqa: PLC0415
    from System.Windows.Threading import DispatcherTimer  # noqa: PLC0415

    st0 = _read_state()

    # ── 根窗口 ──
    win = Window()
    win.WindowStyle = getattr(WindowStyle, "None")
    win.AllowsTransparency = True
    win.Background = Brushes.Transparent
    win.Topmost = True
    win.ShowInTaskbar = False
    win.ResizeMode = getattr(ResizeMode, "NoResize")
    win.Left = 200
    win.Top = 200
    win.Width = 360
    win.Height = 160

    root = Grid()
    win.Content = root

    border = Border()
    border.Background = SolidColorBrush(Color.FromArgb(255, 12, 14, 19))
    border.CornerRadius = CornerRadius(18, 18, 18, 18)
    border.Margin = Thickness(float(PAD), float(PAD), float(PAD), float(PAD))
    eff = DropShadowEffect()
    eff.BlurRadius = 30.0
    eff.ShadowDepth = 0.0
    eff.Opacity = 0.55
    eff.Color = Colors.Black
    border.Effect = eff
    root.Children.Add(border)

    holder = Grid()
    border.Child = holder

    img = Image()
    img.Stretch = Stretch.Uniform
    img.Visibility = Visibility.Collapsed
    holder.Children.Add(img)

    media = MediaElement()
    try:
        media.LoadedBehavior = MediaState.Manual
        media.UnloadedBehavior = MediaState.Manual
    except Exception:  # noqa: BLE001
        pass
    media.Visibility = Visibility.Collapsed
    media.Stretch = Stretch.Uniform
    holder.Children.Add(media)

    txt = TextBlock()
    txt.Foreground = SolidColorBrush(Color.FromArgb(235, 232, 236, 244))
    txt.FontSize = 15
    txt.Margin = Thickness(18, 0, 18, 0)
    txt.Text = ""
    txt.Visibility = Visibility.Collapsed
    txt.HorizontalAlignment = HorizontalAlignment.Center
    txt.VerticalAlignment = VerticalAlignment.Center
    holder.Children.Add(txt)

    st = {"seq": None, "kind": ""}

    def _clip(w: float, h: float, r: float) -> None:
        try:
            g = RectangleGeometry(Rect(0, 0, w, h))
            g.RadiusX = r
            g.RadiusY = r
            border.Clip = g
        except Exception:  # noqa: BLE001
            pass

    def _workarea():
        try:
            from System.Windows import SystemParameters  # noqa: PLC0415
            a = SystemParameters.WorkArea
            return float(a.Left), float(a.Top), float(a.Width), float(a.Height)
        except Exception:  # noqa: BLE001
            return 0.0, 0.0, 1280.0, 800.0

    def _place(w: float, h: float) -> None:
        ax, ay, aw, ah = _workarea()
        px, py = _load_pos()
        if px is None:
            x = ax + (aw - w) / 2.0
            y = ay + (ah - h) / 2.0
        else:
            x, y = px, py
        x = max(ax - w + 80.0, min(x, ax + aw - 80.0))
        y = max(ay, min(y, ay + ah - 60.0))
        win.Left, win.Top = x, y

    def _size_to(cw: float, ch: float, radius: float) -> None:
        w, h = cw + 2 * PAD, ch + 2 * PAD
        win.Width, win.Height = w, h
        border.CornerRadius = CornerRadius(radius, radius, radius, radius)
        _clip(cw, ch, radius)
        _place(w, h)

    def _hide() -> None:
        try:
            if st.get("kind") in ("video", "audio"):
                media.Stop()
                media.Source = None
            win.Hide()
        except Exception:  # noqa: BLE001
            _log("hide fail: " + traceback.format_exc().splitlines()[-1])

    def _show_image(path: str, size: float, radius: float, title: str) -> None:
        bi = BitmapImage()
        bi.BeginInit()
        bi.UriSource = Uri(Path(path).as_uri())
        bi.CacheOption = BitmapCacheOption.OnLoad
        bi.EndInit()
        pw, ph = float(bi.PixelWidth), float(bi.PixelHeight)
        if pw <= 0 or ph <= 0:
            raise RuntimeError("图片读不到尺寸")
        scale = float(size) / max(pw, ph)
        cw, ch = pw * scale, ph * scale
        img.Source = bi
        img.Visibility = Visibility.Visible
        media.Visibility = Visibility.Collapsed
        try:
            media.Stop()
            media.Source = None
        except Exception:  # noqa: BLE001
            pass
        txt.Visibility = Visibility.Collapsed
        _size_to(cw, ch, radius)
        win.Topmost = bool(st.get("topmost", True))
        win.Show()
        st["kind"] = "image"

    def _show_video(path: str, size: float, radius: float, title: str) -> None:
        img.Visibility = Visibility.Collapsed
        img.Source = None
        txt.Visibility = Visibility.Collapsed
        media.Visibility = Visibility.Visible
        media.Source = Uri(Path(path).as_uri())
        st["kind"] = "video"
        st["size"] = float(size)
        st["radius"] = float(radius)
        # 尺寸等 MediaOpened 拿到 NaturalVideoWidth/Height 再定；先给个占位
        _size_to(float(size), float(size) * 9.0 / 16.0, radius)
        win.Topmost = bool(st.get("topmost", True))
        win.Show()
        try:
            media.Play()
        except Exception:  # noqa: BLE001
            pass

    def _show_audio(path: str, size: float, radius: float, title: str) -> None:
        img.Visibility = Visibility.Collapsed
        img.Source = None
        media.Visibility = Visibility.Collapsed
        txt.Text = "♪  " + (title or Path(path).name)
        txt.Visibility = Visibility.Visible
        st["kind"] = "audio"
        _size_to(360.0, 56.0, radius)
        win.Topmost = bool(st.get("topmost", True))
        win.Show()
        # 录音走 MediaElement 的纯音频通道（不显示画面）
        try:
            media.Visibility = Visibility.Collapsed
            media.Source = Uri(Path(path).as_uri())
            media.Play()
        except Exception:  # noqa: BLE001
            _log("audio play fail: " + traceback.format_exc().splitlines()[-1])

    def _apply(s: dict) -> None:
        cmd = str(s.get("cmd") or "")
        st["topmost"] = s.get("topmost", True)
        if cmd == "hide":
            _hide()
        elif cmd == "quit":
            _hide()
            try:
                Application.Current.Shutdown()
            except Exception:  # noqa: BLE001
                pass
        elif cmd == "show":
            kind = str(s.get("kind") or "")
            path = str(s.get("path") or "")
            size = float(s.get("size") or 760)
            radius = float(s.get("radius") or 18)
            title = str(s.get("title") or "")
            if not path or not Path(path).exists():
                _log(f"show: 文件不在 {path}")
                return
            if kind == "image":
                _show_image(path, size, radius, title)
            elif kind == "video":
                _show_video(path, size, radius, title)
            elif kind == "audio":
                _show_audio(path, size, radius, title)
            _log(f"show {kind} {Path(path).name} seq={s.get('seq')}")

    def on_media_opened(sender, args):  # noqa: ANN001
        try:
            if st.get("kind") != "video":
                return
            vw = float(media.NaturalVideoWidth or 0)
            vh = float(media.NaturalVideoHeight or 0)
            if vw > 0 and vh > 0:
                size = float(st.get("size") or 760)
                scale = size / max(vw, vh)
                _size_to(vw * scale, vh * scale, float(st.get("radius") or 18))
        except Exception:  # noqa: BLE001
            _log("media opened fail: " + traceback.format_exc().splitlines()[-1])

    def on_media_ended(sender, args):  # noqa: ANN001
        try:
            if st.get("kind") == "audio":
                _hide()
        except Exception:  # noqa: BLE001
            pass

    media.MediaOpened += on_media_opened
    media.MediaEnded += on_media_ended

    def on_down(sender, e):  # noqa: ANN001
        try:
            if getattr(e, "ClickCount", 1) >= 2:
                _hide()
                return
            win.DragMove()
            _save_pos(win.Left, win.Top)
        except Exception:  # noqa: BLE001
            pass

    def on_right(sender, e):  # noqa: ANN001
        _hide()

    def on_key(sender, e):  # noqa: ANN001
        try:
            if str(e.Key) == "Escape":
                _hide()
        except Exception:  # noqa: BLE001
            pass

    win.MouseLeftButtonDown += on_down
    win.MouseRightButtonUp += on_right
    win.PreviewKeyDown += on_key
    win.Closed += lambda s, e: _save_pos(win.Left, win.Top)

    def tick(sender, e):  # noqa: ANN001
        try:
            s = _read_state()
            seq = s.get("seq")
            if seq is not None and seq != st.get("seq"):
                st["seq"] = seq
                _apply(s)
        except Exception:  # noqa: BLE001
            _log("tick fail: " + traceback.format_exc().splitlines()[-1])

    timer = DispatcherTimer()
    timer.Interval = TimeSpan.FromMilliseconds(180)
    timer.Tick += tick
    timer.Start()

    # 启动即按当前命令文件放一次（丢掉上个进程留下的 hide）
    win.Show()
    win.Hide()
    _log(f"stage ui up pid={os.getpid()} seq0={st0.get('seq')}")
    try:
        app = Application()
        app.ShutdownMode = ShutdownMode.OnExplicitShutdown
        app.Run()
    except Exception:  # noqa: BLE001
        _log("app run fail: " + traceback.format_exc())
    return 0


if __name__ == "__main__":
    try:
        if sys.stdout is None:
            STATE.mkdir(parents=True, exist_ok=True)
            sys.stdout = open(LOG_FILE, "a", encoding="utf-8")
            sys.stderr = sys.stdout
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
