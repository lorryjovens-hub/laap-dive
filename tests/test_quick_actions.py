# -*- coding: utf-8 -*-
"""本地快捷动作（laap_dive_actions）口令解析单测 —— 只测解析，不发任何真实按键。

跑法：python tests/test_quick_actions.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import laap_dive_actions as A  # noqa: E402

PASS = 0


def chk(cond: bool, name: str) -> None:
    global PASS
    if not cond:
        raise AssertionError("FAIL " + name)
    PASS += 1
    print("  ✓", name)


def main() -> int:
    cases = {
        "把音量调大一点": {"kind": "quick", "action": "volumeup", "count": 2},
        "声音小点": {"kind": "quick", "action": "volumedown", "count": 2},
        "静音": {"kind": "quick", "action": "muteon", "count": 1},
        "取消静音": {"kind": "quick", "action": "muteoff", "count": 1},
        "下一个标签页": {"kind": "quick", "action": "nexttab", "count": 1},
        "上一个标签": {"kind": "quick", "action": "previoustab", "count": 1},
        "新开一个标签": {"kind": "quick", "action": "newtab", "count": 1},
        "刷新一下": {"kind": "quick", "action": "refresh", "count": 1},
        "放大页面": {"kind": "quick", "action": "zoomin", "count": 1},
        "缩小页面": {"kind": "quick", "action": "zoomout", "count": 1},
        "重置缩放": {"kind": "quick", "action": "zoomreset", "count": 1},
        "最小化窗口": {"kind": "quick", "action": "minimize", "count": 1},
        "最大化窗口": {"kind": "quick", "action": "maximize", "count": 1},
        "暂停播放": {"kind": "quick", "action": "mediapause", "count": 1},
        "继续播放": {"kind": "quick", "action": "mediaplay", "count": 1},
        "向下滚一屏": {"kind": "wheel", "direction": "down", "notches": 15},
        "往上滚": {"kind": "wheel", "direction": "up", "notches": 15},
    }
    for text, want in cases.items():
        got = A.parse_quick(text)
        chk(got == want, f"{text} → {want.get('action') or want.get('direction')}")

    for text in ("帮我打开知乎", "今天天气怎么样", "写一首诗", "把窗口拖到右边"):
        chk(A.parse_quick(text) is None, f"非快捷口令交回模型：{text}")

    # 上下文「再来一点」：30 秒内 复用上次音量/缩放
    A._LAST.update(action="volumeup", at=__import__("time").time())
    chk(A.try_quick("再来一点") == {"kind": "quick", "action": "volumeup", "count": 2}, "再来一点 复用 volumeup")
    A._LAST.update(action="", at=0.0)
    chk(A.try_quick("再来一点") is None, "没有上下文时 再来一点 不接")

    # 输入层 VK 表（仅 Windows 有意义）
    if sys.platform == "win32":
        import laap_dive_input as IN  # noqa: PLC0415
        chk(IN._vk("ctrl") == 0x11 and IN._vk("f5") == 0x74 and IN._vk("a") == 0x41, "VK 码表：ctrl / f5 / a")

    print(f"\nALL PASS {PASS}/{PASS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
