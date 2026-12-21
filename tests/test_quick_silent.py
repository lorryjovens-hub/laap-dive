# -*- coding: utf-8 -*-
"""自检：静默快捷通道（不问模型、不回话、失败回落）。

不调 PowerShell、不碰真 _state：A.do 被替换成记录器，设置放临时目录。
"""
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "app"))

tmp = Path(tempfile.mkdtemp(prefix="dive-quick-test-"))
os.environ["LAAP_DIVE_SETTINGS"] = str(tmp / "dive-settings.json")

import laap_dive_actions as A  # noqa: E402
import laap_dive_quick as Q  # noqa: E402
import laap_dive_settings as S  # noqa: E402

calls = []


def fake_do(plan):
    calls.append(plan)
    return {"ok": True, "action": plan.get("action")}


A.do = fake_do

ok = 0


def chk(cond, name):
    global ok
    if not cond:
        raise AssertionError("FAIL " + name)
    ok += 1
    print("  ✓", name)


print("— 静默快捷")
chk(S.load()["voice"]["quick_silent"] is True, "默认开启 voice.quick_silent")
chk(S.public_view()["voice"]["quick_silent"] is True, "public_view 汇报 quick_silent")

plan = Q.plan("静音")
chk(plan is not None and plan.get("action") == "muteon", "plan 命中但不执行")
chk(len(calls) == 0, "plan 不触发执行")

res = Q.run("把音量调小一点")
chk(res is not None and res["ok"], "run 命中并执行成功")
chk(res and res["action"] == "volumedown", "返回动作名")
chk(calls and calls[-1].get("action") == "volumedown" and calls[-1].get("count") == 2, "调用的是 volumedown ×2")

before = len(calls)
chk(Q.run("今天天气怎么样") is None, "普通句子交回快脑")
chk(len(calls) == before, "普通句子不触发本地动作")

res = Q.run("静音")
chk(res is not None and res["ok"] and res["action"] == "muteon", "静音口令直接执行")

print("— 关闭静默开关")
S.save({"voice": {"quick_silent": False}})
before = len(calls)
chk(Q.run("静音") is None, "关掉后交回快脑")
chk(len(calls) == before, "关掉后不执行本地动作")
S.save({"voice": {"quick_silent": True}})

print("— 失败回落")
A.do = lambda _plan: {"ok": False, "error": "boom"}
res = Q.run("静音")
chk(res is not None and res["ok"] is False, "动作失败如实返回")
chk("boom" in str(res.get("error")), "错误信息保留")
chk(res.get("action") == "muteon", "失败时也带动作名，方便日志")

A.do = lambda _plan: (_ for _ in ()).throw(RuntimeError("worker down"))
res = Q.run("静音")
chk(res is not None and res["ok"] is False and "RuntimeError" in str(res.get("error")), "worker 抛错不吞")

print(f"\nALL PASS {ok}/{ok}")
