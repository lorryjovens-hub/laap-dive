# -*- coding: utf-8 -*-
"""LAAP-dive 安装包入口（自带 Python + 网关 + 悬浮球，不依赖 D:\\LAAP）。

  python launcher.py start     起网关(8814) + 静态页(8812) + 悬浮球窗口（默认）
  python launcher.py stop      停掉这三样
  python launcher.py status    看活着没

球窗口关掉（右键设置 → 退出，或系统关窗）之后，start 进程会顺手把网关和静态页一起收走。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app"
WEB = ROOT / "web"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

# 状态放哪：跟内嵌在 LAAP-lumen 里的那一套共用同一个家（~/.laap/dive）。
# 定又在前——各模块 import 时就把路径读死了。app/ 不全时退回包内 _state。
try:
    import laap_dive_paths as _PATHS  # noqa: E402
    STATE = _PATHS.state_dir()
except Exception:  # noqa: BLE001
    _PATHS = None
    STATE = ROOT / "_state"
LOGS = STATE / "logs"
PYW = ROOT / "python" / "pythonw.exe"
PYP = ROOT / "python" / "python.exe"
# 仓库里直接跑（没装自带 python 时）→ 退回当前解释器，别让 _spawn 扑空
if not PYW.exists():
    _cur = Path(sys.executable)
    _curw = _cur.with_name("pythonw.exe")
    PYW = _curw if _curw.exists() else _cur
    PYP = _cur

GW_PORT = 8814
WEB_PORT = 8812
CTRL_PORT = 8815

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
NEW_GROUP = 0x00000200   # CREATE_NEW_PROCESS_GROUP
FLAGS = NO_WINDOW | NEW_GROUP


def _log(msg: str) -> None:
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with open(LOGS / "launcher.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def child_env() -> dict:
    e = dict(os.environ)
    # LAAP_ROOT：独立包 = 包根（包里自带 _state/seed3-voice.key 等）；
    # 仓库里跑 = 上一级（D:\LAAP，LAAP 的真身）。以前两种都写 ROOT，仓库里跑会找错地方。
    laap_root = ROOT if (ROOT / "python").exists() else ROOT.parent
    e.update({"LAAP_ROOT": str(laap_root), "LAAP_DIVE_PYTHON": str(PYP), "PYTHONUTF8": "1"})
    if _PATHS is not None:
        for k, v in _PATHS.derived(STATE).items():
            e[k] = str(v)
    else:
        e.update({
            "LAAP_DIVE_STATE_DIR": str(STATE),
            "LAAP_DIVE_SETTINGS": str(STATE / "dive-settings.json"),
            "LAAP_DIVE_TASKS": str(STATE / "dive-tasks"),
            "LAAP_DIVE_WORK": str(STATE / "dive-workspace"),
            "LAAP_DIVE_RECIPES": str(STATE / "dive-recipes.json"),
            "LAAP_DIVE_GEN_DIR": str(STATE / "dive-generated"),
            "LAAP_DIVE_SHOT_DIR": str(STATE / "dive-shots"),
            "LAAP_DIVE_HANA_SESSION": str(STATE / "dive-hana-session.json"),
        })
    return e


def listening(port: int) -> bool:
    s = socket.socket()
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def _dirs() -> None:
    for d in (STATE, LOGS, STATE / "dive-tasks", STATE / "dive-workspace",
              STATE / "dive-generated", STATE / "dive-shots", STATE / "skydive-ball-webview",
              APP / "_scratch"):
        d.mkdir(parents=True, exist_ok=True)


def _spawn(args: list[str], log_name: str) -> subprocess.Popen:
    LOGS.mkdir(parents=True, exist_ok=True)
    logf = open(LOGS / log_name, "a", encoding="utf-8")
    p = subprocess.Popen(args, cwd=str(ROOT), env=child_env(), creationflags=FLAGS,
                         stdout=logf, stderr=logf, stdin=subprocess.DEVNULL)
    _log(f"spawn pid={p.pid} {log_name} {' '.join(args[:4])}")
    return p


def _pids_file() -> Path:
    return STATE / "pids.json"


def _read_pids() -> dict:
    try:
        return json.loads(_pids_file().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _write_pids(d: dict) -> None:
    try:
        _pids_file().write_text(json.dumps(d), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    except Exception:  # noqa: BLE001
        return False


def _kill(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(int(pid))],
                       capture_output=True, timeout=15, creationflags=NO_WINDOW)
    except Exception as exc:  # noqa: BLE001
        _log(f"kill {pid} 失败 {type(exc).__name__}: {exc}")


def _ping(port: int, path: str = "/ping", timeout: float = 1.5) -> str:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"({type(exc).__name__}: {exc})"


def _launcher_alive() -> int:
    p = _read_pids().get("launcher") or 0
    return int(p) if _pid_alive(int(p)) else 0


def cmd_status() -> int:
    pids = _read_pids()
    try:
        _ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        _ver = ""
    print(f"LAAP-dive 状态  v{_ver}" if _ver else "LAAP-dive 状态")
    print(f"  网关 8814   : {'在听' if listening(GW_PORT) else '没起'}  {_ping(GW_PORT) if listening(GW_PORT) else ''}")
    print(f"  静态 8812   : {'在听' if listening(WEB_PORT) else '没起'}")
    print(f"  控制口 8815 : {'在听' if listening(CTRL_PORT) else '没起'}")
    print(f"  悬浮球窗口  : {'在' if _pid_alive(int(pids.get('ball') or 0)) else '不在'}  pid={pids.get('ball')}")
    print(f"  launcher    : {'在' if _launcher_alive() else '不在'}  pid={pids.get('launcher')}")
    return 0


def _kill_port(port: int) -> None:
    """按端口找占着的那位并杀掉（上次异常退出、pids.json 对不上时兜底）。"""
    if sys.platform != "win32" or not listening(port):
        return
    ps = (f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | "
          "Select-Object -ExpandProperty OwningProcess -Unique")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20)
        for line in (r.stdout or "").split():
            if line.strip().isdigit():
                _kill(int(line))
    except Exception:  # noqa: BLE001
        pass


def cmd_stop() -> int:
    pids = _read_pids()
    for key in ("launcher", "ball", "gateway", "web"):
        pid = int(pids.get(key) or 0)
        if pid and _pid_alive(pid):
            _kill(pid)
    for port in (GW_PORT, WEB_PORT, CTRL_PORT):
        _kill_port(port)
    time.sleep(1.0)
    ok = not (listening(GW_PORT) or listening(WEB_PORT))
    print("已停止" if ok else "还有进程没退，再跑一次 stop")
    return 0 if ok else 1


def _pid_image(pid: int) -> str:
    """进程的 exe 路径（拿不到返回空）。用来防 PID 复用：旧 ball 的 pid 可能被别的进程（比如 node.exe）捡走。"""
    try:
        import ctypes  # noqa: PLC0415
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(520)
        size = ctypes.c_ulong(520)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        k32.CloseHandle(h)
        return buf.value if ok else ""
    except Exception:  # noqa: BLE001
        return ""


def _ball_alive(pids: dict) -> bool:
    """球还活着：pid 活着 **且** 还是那个 pythonw（PID 被复用成 node.exe 时不算）。"""
    pid = int(pids.get("ball") or 0)
    if not _pid_alive(pid):
        return False
    img = _pid_image(pid).lower()
    return (not img) or ("python" in img)


def cmd_start(no_ball: bool = False, browser_fallback: bool = True) -> int:
    _dirs()
    other = _launcher_alive()
    if other and other != os.getpid():
        print(f"launcher 已经在跑（pid {other}）。要重启先 stop。")
        return 1
    pids = _read_pids()
    pids["launcher"] = os.getpid()
    _write_pids(pids)

    # 1) 网关
    if not listening(GW_PORT):
        p = _spawn([str(PYW), str(APP / "laap_dive_gateway.py")], "gateway.log")
        pids["gateway"] = p.pid
    # 2) 静态页
    if not listening(WEB_PORT):
        p = _spawn([str(PYW), "-m", "http.server", str(WEB_PORT), "--bind", "127.0.0.1", "--directory", str(WEB)],
                   "web.log")
        pids["web"] = p.pid
    _write_pids(pids)

    for _ in range(60):
        if listening(GW_PORT) and listening(WEB_PORT):
            break
        time.sleep(0.3)
    if not listening(GW_PORT):
        tail = ""
        try:
            tail = (LOGS / "gateway.log").read_text(encoding="utf-8", errors="replace")[-600:]
        except Exception:  # noqa: BLE001
            pass
        print("网关没起来（8814）。日志尾部：\n" + tail)
        return 2
    _log("gateway+web up")

    if no_ball:
        print("网关与静态页已起（--no-ball）")
        return 0

    # 3) 悬浮球窗口（pywebview）；没有 webview 就退回系统浏览器打开同一个页面
    has_webview = False
    try:
        r = subprocess.run([str(PYP), "-c", "import webview; print(1)"], capture_output=True, text=True, timeout=20,
                           creationflags=NO_WINDOW, env=child_env())
        has_webview = r.returncode == 0 and "1" in (r.stdout or "")
    except Exception:  # noqa: BLE001
        has_webview = False

    if has_webview:
        if not _ball_alive(_read_pids()):
            p = _spawn([str(PYW), str(APP / "skydive_ball.py")], "ball.log")
            pids = _read_pids()
            pids["ball"] = p.pid
            _write_pids(pids)
            # 等窗口进程活着（1 秒起步）
            time.sleep(1.5)
        # 4) 守望（常驻）：球退了才收工；网关中途死了就自己拉起来（1 分钟内最多 6 次）
        beat = {"n": 0, "since": time.time()}
        while True:
            time.sleep(2.0)
            if not _ball_alive(_read_pids()):
                _log("ball exited → stop gateway/web")
                break
            if not listening(GW_PORT):
                now = time.time()
                if now - beat["since"] > 60:
                    beat = {"n": 0, "since": now}
                beat["n"] += 1
                if beat["n"] > 6:
                    _log("gateway 反复死（>6 次/分）→ 放弃守望")
                    break
                _log(f"gateway gone → 重新拉起（第 {beat['n']} 次）")
                try:
                    p = _spawn([str(PYW), str(APP / "laap_dive_gateway.py")], "gateway.log")
                    cur = _read_pids()
                    cur["gateway"] = p.pid
                    _write_pids(cur)
                except Exception as exc:  # noqa: BLE001
                    _log(f"respawn gateway fail: {type(exc).__name__}: {exc}")
    else:
        if browser_fallback:
            try:
                webbrowser.open(f"http://127.0.0.1:{WEB_PORT}/skydive-chat-demo.html")
            except Exception:  # noqa: BLE001
                pass
        print(f"本机没有 webview 组件，已用浏览器打开：http://127.0.0.1:{WEB_PORT}/skydive-chat-demo.html")
        while listening(GW_PORT):
            time.sleep(5.0)

    # 收尾
    cur = _read_pids()
    for key in ("gateway", "web"):
        pid = int(cur.get(key) or 0)
        if pid and _pid_alive(pid):
            _kill(pid)
    for port in (GW_PORT, WEB_PORT, CTRL_PORT):
        _kill_port(port)
    return 0


def main() -> int:
    # pythonw 下 sys.stdout 是 None，print 会直接抛异常——换成日志文件
    if sys.stdout is None:
        try:
            LOGS.mkdir(parents=True, exist_ok=True)
            sys.stdout = open(LOGS / "launcher.out.log", "a", encoding="utf-8")
            sys.stderr = sys.stdout
        except Exception:  # noqa: BLE001
            pass
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "start").lower()
    if cmd == "start":
        return cmd_start("--no-ball" in sys.argv)
    if cmd == "status":
        return cmd_status()
    if cmd == "stop":
        return cmd_stop()
    print("用法：launcher.py start|stop|status   [start --no-ball]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
