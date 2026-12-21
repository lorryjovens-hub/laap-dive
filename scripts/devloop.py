#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LAAP-dive 的领活器（持续开发系统的小工具，需要 `gh` CLI 已登录）。

    python scripts/devloop.py status             看队列：ready / doing / blocked / 其它
    python scripts/devloop.py next               领一条 ready（打印工作单；--claim 会打上 doing 标签）
    python scripts/devloop.py pr 42              由 issue #42 生成 PR 描述草稿 .pr-body-42.md
    python scripts/devloop.py new "标题" "验收判据"   直接开一条任务 issue（带 task 模板）

设计边界：它只把队列变成工作单 / 把工作单变成 PR 描述。不做决定、不写代码、不合并。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_HINT = "lorryjovens-hub/laap-dive"


def gh(*args: str) -> tuple[int, str]:
    r = subprocess.run(["gh", *args], cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    return r.returncode, (r.stdout or r.stderr).strip()


def _issues(state: str = "open") -> list[dict]:
    rc, out = gh("issue", "list", "--state", state, "--limit", "80",
                 "--json", "number,title,body,labels,assignees,createdAt,url")
    if rc != 0:
        print(out)
        raise SystemExit(rc)
    return json.loads(out or "[]")


def _labels(it: dict) -> list[str]:
    return [l["name"] for l in it.get("labels", [])]


def cmd_status() -> int:
    items = _issues()
    groups: dict[str, list[dict]] = {"ready": [], "doing": [], "blocked": [], "other": []}
    for it in items:
        ls = _labels(it)
        key = "ready" if "ready" in ls else "doing" if "doing" in ls else "blocked" if "blocked" in ls else "other"
        groups[key].append(it)
    print(f"LAAP-dive 队列（open {len(items)} 条）")
    for key, title in (("ready", "可做"), ("doing", "在做"), ("blocked", "等条件"), ("other", "未分类")):
        print(f"\n[{title}] {len(groups[key])} 条")
        for it in groups[key]:
            print(f"  #{it['number']:<4} {it['title']}  ({it['createdAt'][:10]})")
    return 0


def cmd_next(claim: bool = False) -> int:
    items = [it for it in _issues() if "ready" in _labels(it) and "doing" not in _labels(it)]
    if not items:
        print("没有 ready 且不在 doing 的 issue。先建一条：python scripts/devloop.py new \"标题\" \"验收判据\"")
        return 0
    it = items[0]
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", it["title"]).strip("-").lower()[:32] or "task"
    print("=" * 70)
    print(f"工作单 · #{it['number']} {it['title']}")
    print(f"分支建议： git checkout -b feat/{it['number']}-{slug} main")
    print("=" * 70)
    print(it.get("body") or "(issue 没有正文)")
    print("=" * 70)
    print("做完按顺序跑：")
    print("  python scripts/dev_check.py --web")
    print(f"  python scripts/devloop.py pr {it['number']}")
    if claim:
        rc, out = gh("issue", "edit", str(it["number"]), "--add-label", "doing")
        print(("已打 doing 标签" if rc == 0 else "打标签失败：" + out))
    return 0


def cmd_pr(num: int, title: str | None = None) -> int:
    rc, out = gh("issue", "view", str(num), "--json", "number,title,body,url")
    if rc != 0:
        print(out)
        return rc
    it = json.loads(out)
    pr_title = title or f"{it['title']} (#{num})"
    body = (
        f"## 改了什么\n\n{it['title']}\n\n## 为什么\n\nCloses #{num} — {it['url']}\n\n"
        f"## 怎么验的\n\n- [ ] `python scripts/dev_check.py --web` 全绿\n- [ ] （贴关键输出：PASS 行 / 数字 / 截图路径）\n\n"
        f"## 风险 / 回滚\n\n- [ ] 无破坏性契约变更 / 有（说明）\n"
    )
    p = ROOT / f".pr-body-{num}.md"
    p.write_text(body, encoding="utf-8")
    print(f"PR 标题: {pr_title}")
    print(f"PR 正文草稿: {p}")
    print(f"开 PR: gh pr create --title \"{pr_title}\" --body-file \"{p}\"")
    return 0


def cmd_new(title: str, acceptance: str) -> int:
    body = f"## 背景\n\n（为什么做）\n\n## 要做什么\n\n{title}\n\n## 验收判据\n\n{acceptance}\n\n## 边界\n\n- 不改控制口契约 / 不碰 _state\n"
    rc, out = gh("issue", "create", "--title", title, "--body", body, "--label", "task")
    print(out)
    return rc


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    n = sub.add_parser("next")
    n.add_argument("--claim", action="store_true")
    p = sub.add_parser("pr")
    p.add_argument("num", type=int)
    p.add_argument("--title")
    nn = sub.add_parser("new")
    nn.add_argument("title")
    nn.add_argument("acceptance")
    a = ap.parse_args()
    if a.cmd == "status":
        return cmd_status()
    if a.cmd == "next":
        return cmd_next(a.claim)
    if a.cmd == "pr":
        return cmd_pr(a.num, a.title)
    return cmd_new(a.title, a.acceptance)


if __name__ == "__main__":
    raise SystemExit(main())
