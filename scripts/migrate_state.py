# -*- coding: utf-8 -*-
"""把散在几处的 LAAP-dive 状态并进一个家（~/.laap/dive）。

为什么要并：同一个 dive 曾有三本账——独立包 dist/laap-dive/_state（512 条真实对话）、
内嵌 lumen 时 laap-hardware/_state（10 条）、仓库里 app/_state。同一句话在 A 处说过，
B 处的日历翻不到。现在家只有一个（laap_dive_paths.state_dir()），这个脚本负责搬家。

  python scripts/migrate_state.py            # 合并（幂等，可反复跑）
  python scripts/migrate_state.py --dry-run  # 只看会搬什么

规则（每条都是为了不丢数据）：
  · chat-log.jsonl 按行合并、按 id 去重（没 id 的用 ts+role+text 哈希当 key）、按 ts 排序后重写；
    源文件一个字节都不动（留作底）。
  · 其它文件 / 目录：目标没有才拷；目标已有就不盖（新家可能已经在写新数据了）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import laap_dive_paths as PATHS  # noqa: E402

# 默认要看的三处（存在才看）
DEFAULT_SOURCES = [
    ROOT.parent / "dist" / "laap-dive" / "_state",   # 独立安装包
    ROOT / "_state",                                   # 仓库根（launcher 旧默认）
    APP / "_state",                                    # 仓库 app（更早的默认）
    ROOT.parent / "laap-hardware" / "_state",          # 内嵌 lumen（面板直启旧代码）
]

# dive-shots 是截屏证据（dist 里 200MB / 2096 张），不是记忆——不搬，省得把家撑肿
SKIP_NAMES = {"pids.json", "logs", "skydive-ball-webview", "ball.log", "ball.err.log", "dive-shots"}


def _rec_key(rec: dict) -> str:
    if rec.get("id"):
        return str(rec["id"])
    blob = f"{rec.get('ts')}|{rec.get('role')}|{rec.get('text')}"
    return "h_" + hashlib.sha1(blob.encode("utf-8", "replace")).hexdigest()[:12]


def _load_chatlog(p: Path) -> list[dict]:
    out = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
    except OSError:
        pass
    return out


def merge_chatlog(target: Path, sources: list[Path], dry: bool) -> tuple[int, int, int]:
    """返回 (合并前, 合并后, 新增)。"""
    merged: dict[str, dict] = {}
    order: list[str] = []
    for p in [target, *sources]:
        for rec in _load_chatlog(p):
            k = _rec_key(rec)
            if k in merged:
                continue
            merged[k] = rec
            order.append(k)
    before = len(_load_chatlog(target))
    if dry:
        return before, len(order), len(order) - before
    order.sort(key=lambda k: float(merged[k].get("ts") or 0.0))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for k in order:
            f.write(json.dumps(merged[k], ensure_ascii=False) + "\n")
    tmp.replace(target)
    return before, len(order), len(order) - before


def copy_missing(src: Path, dst: Path, dry: bool) -> int:
    n = 0
    if src.is_file():
        if not dst.exists():
            n += 1
            if not dry:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        return n
    if not src.is_dir():
        return 0
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        if p.is_dir():
            continue
        t = dst / rel
        if t.exists():
            continue
        n += 1
        if not dry:
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, t)
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--state-dir", default="", help="目标家（默认 laap_dive_paths.state_dir()）")
    ap.add_argument("sources", nargs="*", help="额外的源目录")
    a = ap.parse_args()

    home = Path(a.state_dir) if a.state_dir else PATHS.state_dir()
    sources = [Path(x) for x in a.sources] + [p for p in DEFAULT_SOURCES if p.exists()]
    # 源里可能有重复，也可能就是 home 自己——排掉
    seen, uniq = set(), []
    for p in sources:
        rp = str(p.resolve())
        if rp == str(home.resolve()) or rp in seen:
            continue
        seen.add(rp)
        uniq.append(p)

    print(f"家：{home}")
    for p in uniq:
        print(f"源：{p}")

    before, after, added = merge_chatlog(home / "chat-log.jsonl", [p / "chat-log.jsonl" for p in uniq], a.dry_run)
    print(f"chat-log：合并前 {before} → 合并后 {after}（+{added}）")

    copied = 0
    for p in uniq:
        copied += copy_missing(p, home, a.dry_run)
    print(f"其它文件：{'会' if a.dry_run else ''}补 {copied} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
