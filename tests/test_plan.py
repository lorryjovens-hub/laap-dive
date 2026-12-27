# -*- coding: utf-8 -*-
"""LAAP 计划层（laap_dive_plan）：把 before_turn 的生成约束解析成真参数。

跑法：python tests/test_plan.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
_tmp = tempfile.mkdtemp(prefix="dive-plan-test-")
os.environ["LAAP_DIVE_STATE_DIR"] = _tmp
os.environ["LAAP_DIVE_SETTINGS"] = str(Path(_tmp) / "dive-settings.json")
os.environ["LAAP_DIVE_CHATLOG"] = str(Path(_tmp) / "chat-log.jsonl")

SAMPLE = """[LAAP Cognitive Context]
Needs: mode=user cognitive_load=0.20
[LAAP 生成约束]
· 本轮必须先给出计划再动手，不允许直接执行。
· 采样收敛：temperature -0.15（降低发散）。
· 检索深度 12 条（默认 8）。
[需求焦点] competence(缺0.95)、autonomy(缺0.95) —— 本轮若有机会，优先回应此缺口。
Connection to Lorry: 0.95 | Trust: 0.98
Attention Focus: user (curiosity=0.30, load=0.20)
Emotion: neutral (arousal=0.30)
[CONTROL] 通用深度模式: 保持思考深度。每个回答至少包含一个因果追问或一个反事实视角。
"""


def main() -> int:
    import laap_dive_plan as PL
    import laap_dive_gateway as GW
    import laap_dive_textbrain as TB

    s = PL.signals(SAMPLE)
    assert s["temperature_delta"] == -0.15, s
    assert s["retrieval_depth"] == 12
    assert s["must_plan"] is True
    assert ("competence", "0.95") in s["needs_focus"] or any(n == "competence" for n, _ in s["needs_focus"])
    assert s["connection"] == 0.95 and s["trust"] == 0.98
    assert s["attention"] == "user" and s["load"] == 0.2
    assert s["deep_mode"] is True

    p = PL.plan(SAMPLE)
    for k in ("intent", "depth", "temperature", "retrieval_depth", "must_recall", "must_plan"):
        assert k in p, p
    assert abs(p["temperature"] - 0.35) < 1e-6, p["temperature"]   # 0.5 - 0.15
    assert p["retrieval_depth"] == 12 and p["must_plan"] is True
    assert 20 <= p["depth"] <= 320
    line = PL.render(p)
    assert line.startswith("[LAAP 计划]") and "temperature=" in line and "意图=" in line

    # 空上下文 → 默认值、不炸
    p0 = PL.plan("")
    assert p0["temperature"] == 0.5 and p0["must_plan"] is False

    # 文字脑真的用计划里的 temperature；网关 instructions 里有 [LAAP 计划]
    import inspect
    src_tb = inspect.getsource(TB.ask)
    assert "_temp" in src_tb and '"temperature": _temp' in src_tb, "文字脑没用计划 temperature"
    assert "[LAAP 计划]" in GW.session_create()["session"]["instructions"]

    print("PASS laap-dive 计划层（生成约束 → temperature/深度/意图；文字脑 & 网关已接线）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
