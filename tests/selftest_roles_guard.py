# -*- coding: utf-8 -*-
"""自检：五角色路由（laap_dive_roles）+ 安全门（laap_dive_guard）端到端。

跑法：python tests/selftest_roles_guard.py
用临时设置文件（LAAP_DIVE_SETTINGS）隔离，不碰真设置。
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "app"))

tmp = Path(tempfile.mkdtemp(prefix="dive-guard-test-"))
os.environ["LAAP_DIVE_SETTINGS"] = str(tmp / "dive-settings.json")
# 远端候选要求 api_key；这里只用假 key 构造候选链，不会发起请求。
# 让没有密钥的干净环境（CI / 新机器）也能验证「本机装不下 → 云端备胎」。
os.environ.setdefault("LAAP_DIVE_VISION_KEY", "test-only-key")

import laap_dive_guard as G  # noqa: E402
import laap_dive_roles as RL  # noqa: E402
import laap_dive_settings as S  # noqa: E402

ok = 0
def chk(cond, name):
    global ok
    if not cond:
        raise AssertionError("FAIL " + name)
    ok += 1
    print("  ✓", name)

print("— 五角色路由")
chain = RL.candidates("brain")
room = RL.local_room("qwen4:35b-a3b", "http://127.0.0.1:11434/v1")
if room[0]:
    chk(chain and chain[0]["model"] == "qwen4:35b-a3b" and chain[0]["source"] == "local", "brain 首选本机 qwen4:35b-a3b")
    chk(chain[0].get("api_key") == "ollama", "本地端点自动带占位 key")
    chk(any(c["source"] == "legacy" for c in chain), "brain 有云端备胎")
else:
    chk(not any(c["source"] == "local" for c in chain), "本机装不下 qwen4 → 路由不选它（%s）" % room[1])
    chk(chain and chain[0]["source"] == "legacy", "装不下时落到云端备胎")
chk(RL.resolve("decide") is not None, "decide 也有路线")
d = S.public_view()
chk("models" in d and d["models"]["resolved"]["brain"]["primary"] is not None, "public_view 汇报路由解析")

print("— 安全门：判定次序")
chk(G.evaluate("web_search", {"query": "x"})["verdict"] == "allow", "只读工具放行")
v = G.evaluate("run_command", {"command": "rm -rf /"})
chk(v["verdict"] == "block", "硬拒：rm -rf /")
v = G.evaluate("run_command", {"command": "format c:"})
chk(v["verdict"] == "block", "硬拒：format c:")
v = G.evaluate("run_command", {"command": "echo hello"})
chk(v["verdict"] == "allow", "普通命令放行")

print("— 风险词 → 挂起 → 确认")
v = G.evaluate("run_command", {"command": "del D:\\x.txt"})
chk(v["verdict"] in ("block", "confirm"), "删文件被拦/要确认")
v = G.evaluate("type_text", {"text": "帮我发送这封邮件"})
chk(v["verdict"] == "confirm" and v.get("code"), "风险词「发送」→ confirm + code")
code = v["code"]
got = G.take_confirm("确认 " + code)
chk(len(got) == 1 and got[0]["tool"] == "type_text", "「确认 <code>」放行挂起项")
v2 = G.evaluate("type_text", {"text": "帮我发送这封邮件"})
chk(v2["verdict"] == "allow", "放行后同一次动作 allow_once 生效")
v3 = G.evaluate("type_text", {"text": "帮我发送这封邮件"})
chk(v3["verdict"] == "confirm", "再要一次还得再确认")

print("— 重复守卫")
G.mark_done("run_command", {"command": "echo 1"})
v = G.evaluate("run_command", {"command": "echo 1"})
chk(v["verdict"] == "block" and "重复" in v["reason"], "8 秒内同动作重复 → block")
v = G.evaluate("run_command", {"command": "echo 2"})
chk(v["verdict"] == "allow", "不同参数照常放行")

print("— 模式切换")
S.save({"guard": {"mode": "dry_run"}})
v = G.evaluate("run_command", {"command": "echo 3"})
chk(v["verdict"] == "block" and "dry_run" in v["reason"], "dry_run：只说不做")
S.save({"guard": {"mode": "confirm_all"}})
v = G.evaluate("run_command", {"command": "echo 4"})
chk(v["verdict"] == "confirm", "confirm_all：都要点头")
S.save({"guard": {"mode": "standard"}})
v = G.evaluate("run_command", {"command": "echo 5"})
chk(v["verdict"] == "allow", "切回 standard")

print("— Calm 守卫 / 接管暂停")
S.save({"guard": {"calm_ms": 0}})
t0 = time.time()
okw, why = G.calm_wait("click")
chk(okw and (time.time() - t0) < 0.05, "calm_ms=0 不等")
S.save({"guard": {"calm_ms": 200}})
G.note_user_speech()
okw, why = G.calm_wait("click")
chk(not okw and "撤手" in why, "用户正在说话 → 撤手")
time.sleep(1.3)
okw, why = G.calm_wait("click")
chk(okw, "安静下来后照常动手")
_, _ = G.calm_wait("web_search")  # 非 UI 工具不等待

print("— 否定词不算风险")
v = G.evaluate("type_text", {"text": "不要删除这个文件"})
# type_text 的文本里含「删除」但前面是「不要」→ 不因风险词 confirm（可能被重复守卫拦，不是 confirm）
chk(v["verdict"] != "confirm", "「不要删除」不触发风险确认")

print(f"\nALL PASS {ok}/{ok}")
