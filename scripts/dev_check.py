#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LAAP-dive 的本地门（= .github/workflows/ci.yml 的本地版）。

    python scripts/dev_check.py            # Python：编译所有 app/*.py + launcher.py + 全部单测（tests/ 自动发现）
    python scripts/dev_check.py --web      # 再加前端 typecheck + build（需要 node + npm）
    python scripts/dev_check.py --quick    # 只编译，不跑单测

退出码 0 = 全过；非 0 = 失败（逐项打印 PASS/FAIL，不吞错误）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
WEB = ROOT / "web"


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 600) -> tuple[int, str]:
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=str(cwd or ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           env={**os.environ, "PYTHONUTF8": "1"})
        out = (r.stdout + r.stderr).strip()
        return r.returncode, (out + f"\n  ({time.time() - t0:.1f}s)").strip()
    except subprocess.TimeoutExpired:
        return 124, f"超时 {timeout}s: {' '.join(cmd)}"
    except FileNotFoundError as e:
        return 127, f"找不到命令: {e}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", action="store_true", help="连带前端 typecheck + build")
    ap.add_argument("--quick", action="store_true", help="只编译")
    a = ap.parse_args()

    results: list[tuple[str, int, str]] = []

    files = sorted(str(p) for p in APP.glob("*.py")) + [str(ROOT / "launcher.py")]
    rc, out = run([sys.executable, "-m", "py_compile", *files])
    results.append(("python 编译（%d 文件）" % len(files), rc, out))

    if not a.quick:
        # 自动发现 tests/ 下全部 test_*.py / selftest_*.py（新增一个用例自动进门，不用改这里）
        for t in sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests").glob("*.py")
                        if p.name.startswith(("test_", "selftest_"))):
            rc, out = run([sys.executable, str(ROOT / t)], timeout=180)
            tail = "\n".join(out.splitlines()[-3:])
            results.append((f"单测 · {Path(t).stem}", rc, tail))

    if a.web:
        npm = shutil.which("npm") or shutil.which("npm.cmd")
        if not npm:
            results.append(("web · typecheck+build", None, "本机没有 npm —— 跳过前端门（CI 会跑）"))
        else:
            if not (WEB / "node_modules").exists():
                rc, out = run([npm, "ci", "--no-audit", "--no-fund"], cwd=WEB, timeout=900)
                results.append(("web · npm ci", rc, "\n".join(out.splitlines()[-3:])))
                if rc != 0:
                    return _report(results)
            rc, out = run([npm, "run", "typecheck"], cwd=WEB)
            results.append(("web · typecheck", rc, "\n".join(out.splitlines()[-5:])))
            rc, out = run([npm, "run", "build"], cwd=WEB)
            results.append(("web · build", rc, "\n".join(out.splitlines()[-1:])))
    return _report(results)


def _report(results: list[tuple[str, int | None, str]]) -> int:
    print("\n[dev_check]")
    bad = 0
    for name, rc, out in results:
        if rc is None:
            print(f"  SKIP  {name}  ({out})")
            continue
        mark = "PASS" if rc == 0 else "FAIL"
        bad += rc != 0
        print(f"  {mark}  {name}")
        if rc != 0 and out:
            for line in out.splitlines()[-6:]:
                print(f"        {line}")
    print(f"[dev_check] {'全部通过' if bad == 0 else str(bad) + ' 项失败'}")
    try:
        hook = subprocess.run(["git", "config", "--get", "core.hooksPath"], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=5)
        if hook.returncode != 0 or hook.stdout.strip() != "scripts/hooks":
            print("  TIP    pre-push 门还没启用：git config core.hooksPath scripts/hooks")
    except Exception:  # noqa: BLE001
        pass
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
