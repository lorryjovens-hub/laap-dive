# -*- coding: utf-8 -*-
"""主动观察的规则单测：用假屏幕（stub screentok）把 R1 错误标题 / R3 久停 / 闸门 跑一遍。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
# 隔离：写到临时 state，别污染真账本
tmp = tempfile.mkdtemp(prefix="dive-proactive-")
os.environ["LAAP_DIVE_STATE_DIR"] = tmp
os.environ["LAAP_DIVE_CHATLOG"] = os.path.join(tmp, "chat-log.jsonl")

import laap_dive_chatlog as CL  # noqa: E402
import laap_dive_proactive as P  # noqa: E402


class FakeST:
    def __init__(self) -> None:
        self.info = {"ok": True, "hash": "h0", "app": "记事本", "summary": "", "tokens": "t"}

    def compile_tokens(self, deep: bool = False):
        return dict(self.info)


fst = FakeST()
P._screen = lambda: fst
said = []
P._CLIENTS_FN = lambda: 1
P._ON_SPEAK = lambda text, meta: said.append((text, meta))

ok = True


def chk(name: str, cond: bool, extra: str = "") -> None:
    global ok
    print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra else ""))
    ok = ok and bool(cond)


# 1) 普通屏：不该出声
d1 = P.tick_once(now=1000.0)
chk("普通屏安静", d1["kind"] == "quiet" and not d1["speak"], str(d1.get("why")))

# 2) 换到带「错误」的窗口：R1 开口
fst.info = {"ok": True, "hash": "h1", "app": "记事本 —— 发生错误", "summary": ""}
d2 = P.tick_once(now=1010.0)
chk("错误标题触发 R1", d2["kind"] == "error_title" and d2["speak"], d2.get("text", ""))
chk("回调被调用", len(said) == 1 and ("错误" in said[0][0] or "报错" in said[0][0]))
chk("写进对话账本(source=proactive)", any(r.get("source") == "proactive" for r in CL.load_all()))

# 3) 立刻又换一个错误屏：被 min_gap 闸门挡
fst.info = {"ok": True, "hash": "h2", "app": "Chrome - Error 崩溃", "summary": ""}
d3 = P.tick_once(now=1020.0)
chk("间隔未到被闸住", not d3["speak"] and "不到" in str(d3.get("why")), str(d3.get("why")))

# 4) 过了 min_gap 后同一屏没变：不重复说
fst.info = {"ok": True, "hash": "h2", "app": "Chrome - Error 崩溃", "summary": ""}
d4 = P.tick_once(now=1400.0)
chk("同屏不重复占", not d4["speak"], str(d4.get("why")))

# 5) 久停（同一屏 13 分钟）：R3 开口（先手动把 same_since 拨回去 + 清掉上次发言）
P._PREV["same_since"] = 2000.0 - 13 * 60
P._STATE["last_spoke_ts"] = 0.0
P._STATE["speak_times"] = []
d5 = P.tick_once(now=2000.0)
chk("久停触发 R3", d5["kind"] == "idle" and d5["speak"], d5.get("text", ""))

# 6) 没人连客户端：只观察不说话
fst.info = {"ok": True, "hash": "h9", "app": "记事本 错误", "summary": ""}
P._CLIENTS_FN = lambda: 0
P._STATE["last_spoke_ts"] = 0.0
P._STATE["speak_times"] = []
d6 = P.tick_once(now=3000.0)
chk("没人在场不开口", not d6["speak"] and "没人在场" in str(d6.get("why")), str(d6.get("why")))

# 7) 每小时上限
P._CLIENTS_FN = lambda: 1
P._STATE["last_spoke_ts"] = 0.0
P._STATE["speak_times"] = [3000.0 - i for i in range(4)]  # 已经说了 4 次
fst.info = {"ok": True, "hash": "h10", "app": "记事本 新错误", "summary": ""}
d7 = P.tick_once(now=3000.0)
chk("每小时上限生效", not d7["speak"] and "小时" in str(d7.get("why")), str(d7.get("why")))

print("\n" + ("ALL PASS" if ok else "SOME FAILED"))
sys.exit(0 if ok else 1)
