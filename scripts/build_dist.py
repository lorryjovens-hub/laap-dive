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
    caps = {k: True for k in ("vision", "camera", "browser", "brain", "recipes", "image", "video", "hana", "pi")}
    return {
        "capabilities": caps,
        "vision": {"base": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": ""},
        "voice": {"api_key": ""},
        "gateway": {"ws_url": "ws://127.0.0.1:8814", "control_url": "http://127.0.0.1:8815"},
        "hana": {"base": "", "token": ""},
        "browser": {"headless": False},
    }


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
    print(f"  app: {len(list(app_dir.glob('*.py')))} 个 py + scripts")

    # 3) web
    if not WEB_DIST.exists():
        raise SystemExit("web/dist 不存在——先在 web/ 里 npm install && npm run build")
    web_dir = out / "web"
    if web_dir.exists():
        shutil.rmtree(web_dir)
    _robocopy(WEB_DIST, web_dir)
    print("  web: 已拷")

    # 4) launcher
    shutil.copy2(ROOT / "launcher.py", out / "launcher.py")

    # 5) _state（不覆盖已有设置）
    st = out / "_state"
    for d in (st / "logs", st / "dive-tasks", st / "dive-workspace", st / "dive-generated",
              st / "dive-shots", st / "skydive-ball-webview"):
        d.mkdir(parents=True, exist_ok=True)
    sp = st / "dive-settings.json"
    if not sp.exists():
        sp.write_text(json.dumps(default_settings(), ensure_ascii=False, indent=1), encoding="utf-8")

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

    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    n = sum(1 for f in out.rglob("*") if f.is_file())
    print(f"✓ {n} 文件 / {total / 1e6:.1f} MB / {time.time() - t0:.0f}s")

    if zip_out:
        z = out.parent / f"{out.name}-win-x64.zip"
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for f in out.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(out.parent))
        print(f"✓ zip: {z.name} {z.stat().st_size / 1e6:.1f} MB")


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
