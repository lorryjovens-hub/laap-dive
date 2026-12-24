# -*- coding: utf-8 -*-
"""打 LAAP-dive 的安装程序（NSIS，用户级安装到 %LOCALAPPDATA%\\Programs\\LAAP-dive）。

用的 makensis 是 Tauri 随包带的那个（%LOCALAPPDATA%\\tauri\\NSIS\\Bin\\makensis.exe），
不用另外装 Inno/NSIS。脚本本体在 scripts/installer_laap_dive.nsi。

    python scripts/make_installer.py            # 编译（读 dist/laap-dive）
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NSI = ROOT / "scripts" / "installer_laap_dive.nsi"
DIST = Path(os.environ.get("LAAP_DIVE_DIST") or r"D:\LAAP\dist\laap-dive")
OUT = Path(os.environ.get("LAAP_DIVE_SETUP") or r"D:\LAAP\dist\LAAP-dive-setup.exe")


def makensis() -> Path:
    cands = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "tauri" / "NSIS" / "Bin" / "makensis.exe",
        Path(r"C:\Program Files (x86)\NSIS\makensis.exe"),
        Path(r"C:\Program Files\NSIS\makensis.exe"),
    ]
    for c in cands:
        if c.is_file():
            return c
    raise SystemExit("找不到 makensis.exe（看过 %LOCALAPPDATA%\\tauri\\NSIS 与 Program Files）")


def main() -> int:
    nsis = makensis()
    if not (DIST / "python" / "pythonw.exe").is_file() or not (DIST / "launcher.py").is_file():
        raise SystemExit(f"dist 不完整：{DIST}（先跑 scripts/build_dist.py）")
    if not (DIST / "app" / "vendor" / "wv2" / "Microsoft.Web.WebView2.Core.dll").is_file():
        raise SystemExit("dist 缺 app/vendor/wv2 —— 球窗口起不来（build_dist 要拷 vendor）")
    t0 = time.time()
    # 脚本里的 OutFile 指到 OUT；其余路径写死为默认 dist，环境变量可覆盖 dist 目录
    env = dict(os.environ)
    r = subprocess.run([str(nsis), "/V2", str(NSI)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    print(out[-1500:])
    if r.returncode != 0 or not OUT.is_file():
        print("编译失败 rc=", r.returncode)
        return 1
    print(f"✓ {OUT.name} {OUT.stat().st_size / 1e6:.1f} MB  {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
