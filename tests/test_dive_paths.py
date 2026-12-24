#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""laap_dive_paths 契约：家只有一个（~/.laap/dive），env 可覆盖，派生路径全在同一个家里。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import laap_dive_paths as P  # noqa: E402


def main() -> int:
    # 1) 默认 = ~/.laap/dive
    old = os.environ.pop("LAAP_DIVE_STATE_DIR", None)
    try:
        assert P.state_dir() == Path.home() / ".laap" / "dive", P.state_dir()
    finally:
        if old is not None:
            os.environ["LAAP_DIVE_STATE_DIR"] = old

    # 2) env 覆盖
    os.environ["LAAP_DIVE_STATE_DIR"] = str(ROOT / "_scratch" / "_paths_test")
    assert P.state_dir().name == "_paths_test"

    # 3) derived 全在里面 + ensure_env 只填空不覆盖
    d = P.state_dir()
    dd = P.derived(d)
    assert dd["LAAP_DIVE_CHATLOG"] == d / "chat-log.jsonl"
    for k, v in dd.items():
        assert str(v).startswith(str(d)), (k, v)
    os.environ["LAAP_DIVE_SETTINGS"] = str(d / "custom.json")     # 已设的不能被盖
    os.environ.pop("LAAP_DIVE_CHATLOG", None)
    P.ensure_env()
    assert os.environ["LAAP_DIVE_SETTINGS"] == str(d / "custom.json")
    assert os.environ["LAAP_DIVE_CHATLOG"] == str(d / "chat-log.jsonl")
    print("PASS laap_dive_paths（默认家 / env 覆盖 / derived / 不覆盖已设值）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
