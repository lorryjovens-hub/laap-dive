# -*- coding: utf-8 -*-
"""安装 SenseVoice 本地转写模型（可选引擎）。

用法：
    python scripts/setup_sensevoice.py                 # 下载模型到 D:\\LAAP\\models\\sense-voice 并校验
    python scripts/setup_sensevoice.py --dir D:\\x     # 换个目录（要配 LAAP_DIVE_SENSEVOICE_DIR 环境变量）
    python scripts/setup_sensevoice.py --check         # 只检查，不下载

模型来自 csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17（SenseVoice Small，int8）：
    model.int8.onnx   239,233,841 字节   sha256 c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51
    tokens.txt            315,894 字节   sha256 f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc
下载后逐字节校验大小 + sha256，不符就当没下过（重下）。需先 pip install sherpa-onnx（numpy 自带）。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
import urllib.request
from pathlib import Path

REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
REV = "2365baeacb507f821a0c8120fcee3d484dba7a07"
FILES = [
    {"name": "model.int8.onnx", "bytes": 239233841,
     "sha256": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"},
    {"name": "tokens.txt", "bytes": 315894,
     "sha256": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"},
]
MIRRORS = ["https://hf-mirror.com", "https://huggingface.co"]
DEFAULT_DIR = Path(os.environ.get("LAAP_ROOT") or r"D:\LAAP") / "models" / "sense-voice"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def valid(path: Path, spec: dict) -> bool:
    try:
        return path.stat().st_size == spec["bytes"] and sha256_of(path) == spec["sha256"]
    except OSError:
        return False


def download(spec: dict, target: Path) -> None:
    if valid(target, spec):
        print(f"  已存在且校验通过：{spec['name']}")
        return
    part = target.with_suffix(target.suffix + ".part")
    errors = []
    for base in MIRRORS:
        url = f"{base}/{REPO}/resolve/{REV}/{spec['name']}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "LAAP-dive-SenseVoice-Setup/1.0"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 不吃环境代理（死代理踩过）
            with opener.open(req, timeout=60) as resp, part.open("wb") as f:
                total = int(resp.headers.get("Content-Length") or spec["bytes"])
                done, last = 0, 0.0
                while True:
                    block = resp.read(1024 * 1024)
                    if not block:
                        break
                    f.write(block)
                    done += len(block)
                    now = time.time()
                    if now - last >= 2.0:
                        last = now
                        print(f"  {spec['name']} {done * 100 // max(1, total)}%", flush=True)
            if part.stat().st_size != spec["bytes"]:
                raise RuntimeError(f"大小不符 {part.stat().st_size} != {spec['bytes']}")
            if sha256_of(part) != spec["sha256"]:
                raise RuntimeError("sha256 不符")
            os.replace(part, target)
            print(f"  下载完成并校验通过：{spec['name']}")
            return
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{base}: {type(exc).__name__}: {exc}")
            try:
                part.unlink()
            except OSError:
                pass
    raise SystemExit("下载失败：" + " | ".join(errors))


def check(d: Path) -> bool:
    ok = True
    for spec in FILES:
        if valid(d / spec["name"], spec):
            print(f"  ✓ {spec['name']}")
        else:
            print(f"  ✗ {spec['name']} 缺失或校验不符")
            ok = False
    try:
        import sherpa_onnx  # noqa: F401
        print(f"  ✓ sherpa_onnx {getattr(sherpa_onnx, '__version__', '?')}")
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ sherpa_onnx 未安装（pip install sherpa-onnx）：{exc}")
        ok = False
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(DEFAULT_DIR))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    d = Path(a.dir)
    if a.check:
        return 0 if check(d) else 1
    d.mkdir(parents=True, exist_ok=True)
    for spec in FILES:
        download(spec, d / spec["name"])
    return 0 if check(d) else 1


if __name__ == "__main__":
    sys.exit(main())
