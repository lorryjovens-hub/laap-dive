# -*- coding: utf-8 -*-
"""把 LAAP-dive 打成自带 Python 的独立包（Windows）。

    python scripts/build_dist.py --out D:/LAAP/dist/laap-dive --python-src <python 运行时目录> [--zip]

产物布局：
  python\\      自带 CPython（从 --python-src 拷；需要 sys-packages 里有 websockets/requests/PIL/bs4/webview/pythonnet）
  app\\         app/*.py + app/scripts/*.ps1（PowerShell 动作工人 / UIA 找元素）
  web\\         web/dist 的构建产物（先 cd web && npm run build）
  launcher.py   入口（start / stop / status）
  _state\\       空设置 + 日志目录
  LAAP-dive.cmd / -stop.cmd / -status.cmd
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
WEB_DIST = ROOT / "web" / "dist"

CMD_START = '@echo off\r\ncd /d "%~dp0"\r\nstart "" "%~dp0python\\pythonw.exe" "%~dp0launcher.py" start\r\n'
CMD_STOP = ('@echo off\r\nchcp 65001 >nul\r\nset PYTHONUTF8=1\r\ncd /d "%~dp0"\r\n'
            '"%~dp0python\\python.exe" "%~dp0launcher.py" stop\r\ntimeout /t 2 >nul\r\n')
CMD_STATUS = ('@echo off\r\nchcp 65001 >nul\r\nset PYTHONUTF8=1\r\ncd /d "%~dp0"\r\n'
              '"%~dp0python\\python.exe" "%~dp0launcher.py" status\r\npause\r\n')


def _robocopy(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["robocopy", str(src), str(dst), "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP",
                        "/MT:8", "/XD", "__pycache__", "/XF", "*.pyc"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode >= 8:
        raise RuntimeError(f"robocopy {src} → {dst} 失败 rc={r.returncode}\n{r.stdout[-500:]}")


def default_settings() -> dict:
    """包里的默认设置：直接取 app 里的 DEFAULTS（单一出处，新加的能力开关才会同步）。"""
    try:
        if str(APP) not in sys.path:
            sys.path.insert(0, str(APP))
        import laap_dive_settings as _S  # noqa: PLC0415
        return json.loads(json.dumps(_S.DEFAULTS, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        caps = {k: True for k in ("vision", "camera", "browser", "brain", "recipes", "image", "video", "hana", "pi")}
        return {
            "capabilities": caps,
            "vision": {"base": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": ""},
            "voice": {"api_key": ""},
            "gateway": {"ws_url": "ws://127.0.0.1:8814", "control_url": "http://127.0.0.1:8815"},
            "hana": {"base": "", "token": ""},
            "browser": {"headless": False},
        }


SECRET_TEXT_SUFFIX = {".json", ".py", ".txt", ".cmd", ".ps1", ".md", ".js", ".ts", ".html", ".css", ".ya?ml", ".ini"}
_SECRET_PATTERNS = [
    ("sk-", r"sk-[A-Za-z0-9]{20,}"),                     # OpenAI/DeepSeek 风格
    ("uuid-key", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
]
_KEY_FIELDS = ("api_key", "apikey", "token", "secret", "password")


def _scrub_runtime(out: Path) -> None:
    """删掉开发机留下的运行期产物：_state（含密钥）、日志、webview 配置、旧构建残留。"""
    for d in (out / "_state", out / "_logs", out / "_scratch", out / "laap-hardware",
              out / "app" / "_state", out / "app" / "_scratch"):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    # WebView2 的浏览器配置（cookie / localStorage / 缓存）落在 python.exe 旁边
    for d in out.rglob("*.WebView2"):
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    for f in out.rglob("*.key"):
        try:
            f.unlink()
        except OSError:
            pass


def _scan_secrets(out: Path) -> list:
    """分发包里的密钥材料：.key 文件、非空 api_key/token、key 形状的字符串。"""
    import re
    hits: list = []
    for f in out.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(out)
        if rel.parts and rel.parts[0] == "python":
            continue  # 第三方库不扫（几十万文件、且不是我们写进去的）
        if f.suffix.lower() == ".key":
            hits.append(f"{rel} （.key 文件）")
            continue
        if f.suffix.lower() not in SECRET_TEXT_SUFFIX:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if f.suffix.lower() == ".json":
            try:
                data = json.loads(text)
            except Exception:  # noqa: BLE001
                data = None
            stack = [data] if data is not None else []
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    for k, v in cur.items():
                        if isinstance(v, str) and v.strip() and any(t in str(k).lower() for t in _KEY_FIELDS):
                            hits.append(f"{rel} 字段 {k} 非空")
                        elif isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(cur, list):
                    stack.extend(x for x in cur if isinstance(x, (dict, list)))
        for name, pat in _SECRET_PATTERNS:
            m = re.search(pat, text)
            if m:
                hits.append(f"{rel} 命中 {name}: {m.group(0)[:12]}…")
    return hits


def build(out: Path, python_src: Path | None, zip_out: bool = False) -> None:
    t0 = time.time()
    print(f"→ 目标 {out}")
    out.mkdir(parents=True, exist_ok=True)

    # 1) 自带 python
    py_dir = out / "python"
    if python_src and python_src.exists() and (not (py_dir / "python.exe").exists()):
        print("  python: 拷运行时 …")
        _robocopy(python_src, py_dir)
    elif (py_dir / "python.exe").exists():
        print("  python: 已有，复用")
    else:
        print("  ! 没有自带 python：给 --python-src <目录>，或让目标目录里已有 python\\")

    # 2) app（含 scripts/*.ps1）
    app_dir = out / "app"
    if app_dir.exists():
        shutil.rmtree(app_dir)
    app_dir.mkdir(parents=True)
    for f in sorted(APP.glob("*.py")):
        shutil.copy2(f, app_dir / f.name)
    if (APP / "scripts").exists():
        _robocopy(APP / "scripts", app_dir / "scripts")
    # vendor/wv2：WPF 悬浮球要的 WebView2 DLL（Core/Wpf/Loader）。
    # 以前漏拷 → 球启动 3 秒就退出（ball.log：缺 Microsoft.Web.WebView2.Core.dll），
    # launcher 见球退了就把网关和静态页一起收走 = 整个包开箱即用不了。
    if (APP / "vendor").exists():
        _robocopy(APP / "vendor", app_dir / "vendor")
    print(f"  app: {len(list(app_dir.glob('*.py')))} 个 py + scripts + vendor")

    # 3) web
    if not WEB_DIST.exists():
        raise SystemExit("web/dist 不存在——先在 web/ 里 npm install && npm run build")
    web_dir = out / "web"
    if web_dir.exists():
        shutil.rmtree(web_dir)
    _robocopy(WEB_DIST, web_dir)
    print("  web: 已拷")

    # 4) launcher + VERSION
    shutil.copy2(ROOT / "launcher.py", out / "launcher.py")
    if (ROOT / "VERSION").exists():
        shutil.copy2(ROOT / "VERSION", out / "VERSION")

    # 5) _state：**只放一个空模板**，绝不带开发机上的真设置。
    # 以前这里是「已有就不覆盖」→ 上一次跑过的 _state/dive-settings.json（含语音 key、
    # 视觉 key）和 _state/seed3-voice.key 原样留在包里，被打进 zip 和安装程序。
    # 现在每次整棵删掉重建：默认设置里 api_key 为空字符串。
    _scrub_runtime(out)
    st = out / "_state"
    for d in (st / "logs", st / "dive-tasks", st / "dive-workspace", st / "dive-generated",
              st / "dive-shots", st / "skydive-ball-webview"):
        d.mkdir(parents=True, exist_ok=True)
    (st / "dive-settings.json").write_text(
        json.dumps(default_settings(), ensure_ascii=False, indent=1), encoding="utf-8")

    # 6) 快捷入口
    (out / "LAAP-dive.cmd").write_text(CMD_START, encoding="ascii")
    (out / "LAAP-dive-stop.cmd").write_text(CMD_STOP, encoding="ascii")
    (out / "LAAP-dive-status.cmd").write_text(CMD_STATUS, encoding="ascii")

    # 7) 自检
    pyp = py_dir / "python.exe"
    if pyp.exists():
        r = subprocess.run([str(pyp), "-m", "compileall", "-q", str(app_dir), str(out / "launcher.py")],
                           capture_output=True, text=True, timeout=180)
        print("  编译 app:", "OK" if r.returncode == 0 else (r.stdout + r.stderr)[-300:])

    # 7.5) 密钥闸：分发包里出现任何密钥材料 → 直接不让出包。
    leaks = _scan_secrets(out)
    if leaks:
        print("✗ 密钥闸拦下：分发包里有密钥材料，先清掉再打")
        for hit in leaks[:40]:
            print("   ", hit)
        raise SystemExit(2)
    print("  密钥闸: 无密钥材料")

    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    n = sum(1 for f in out.rglob("*") if f.is_file())
    print(f"✓ {n} 文件 / {total / 1e6:.1f} MB / {time.time() - t0:.0f}s")

    if zip_out:
        # 包里只带「能跑起来」的东西：运行期产物（截屏 200MB、webview 缓存 50MB、日志、聊天账）
        # 一律不进分发包 —— 既让包大四倍，又把上一位用户的屏幕截进去了。
        skip_parts = {"dive-shots", "skydive-ball-webview", "logs", "__pycache__", "dive-tasks",
                      "dive-workspace", "dive-generated", "dive-tools", "_logs", "_scratch",
                      "laap-hardware", "python.exe.WebView2"}
        skip_names = {"pids.json", "skydive-ball-window.json", "dive-screentok.json", "chat-log.jsonl",
                      "dive-profile.json", "dive-app-index.json"}
        z = out.parent / f"{out.name}-win-x64.zip"
        n = 0
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for f in out.rglob("*"):
                if not f.is_file():
                    continue
                rel = f.relative_to(out)
                if skip_parts & set(rel.parts) or f.name in skip_names or f.suffix.lower() in (".log", ".pyc", ".key"):
                    continue
                if any(part.endswith(".WebView2") for part in rel.parts):
                    continue
                zf.write(f, str(f.relative_to(out.parent)))
                n += 1
        print(f"✓ zip: {z.name} {z.stat().st_size / 1e6:.1f} MB ({n} 文件)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT.parent / "dist" / "laap-dive"))
    ap.add_argument("--python-src", default=os.environ.get("LAAP_PYTHON_RUNTIME", ""))
    ap.add_argument("--zip", action="store_true")
    a = ap.parse_args()
    build(Path(a.out), Path(a.python_src) if a.python_src else None, a.zip)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
