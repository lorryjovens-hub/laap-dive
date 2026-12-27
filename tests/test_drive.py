# -*- coding: utf-8 -*-
"""内驱驱动层（laap_dive_drive）回归：没有写死人设，全部由状态数值渲染。

跑法：python tests/test_drive.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
_tmp = tempfile.mkdtemp(prefix="dive-drive-test-")
os.environ["LAAP_DIVE_STATE_DIR"] = _tmp
os.environ["LAAP_DIVE_SETTINGS"] = str(Path(_tmp) / "dive-settings.json")
os.environ["LAAP_DIVE_CHATLOG"] = str(Path(_tmp) / "chat-log.jsonl")


def main() -> int:
    import laap_dive_drive as D
    import laap_dive_gateway as GW
    import laap_dive_textbrain as TB

    s = D.snapshot()
    assert "drives" in s and "invariants" in s and "growth" in s
    f = D.field(s)
    for k in ("top", "depth", "tone", "behaviour", "familiarity", "must_recall", "days", "turns"):
        assert k in f, f
    assert 20 <= f["depth"] <= 260, f["depth"]
    ins = D.instruction()
    assert "[LAAP 内驱场]" in ins and "[陪伴]" in ins and "[这一轮]" in ins

    # 陪伴账：bump 一次 +1 轮
    b0 = D.growth()
    D.bump("在吗", "在。")
    b1 = D.growth()
    assert b1["turns"] == b0["turns"] + 1, (b0, b1)
    assert b1["first_talk"] > 0

    # 人设 prompt 已经不在网关/文字脑里（不靠提示词工程）
    assert not hasattr(GW, "PERSONA"), "网关还留着写死的 PERSONA"
    assert not hasattr(TB, "TEXT_PERSONA"), "文字脑还留着写死的 TEXT_PERSONA"
    sc = GW.session_create()
    instr = sc["session"]["instructions"]
    assert "[LAAP 内驱场]" in instr, instr[:200]

    # 熟悉度随陪伴单调上涨（同一状态，天数/轮数更多 → 越大）
    f_young = D.field({"drives": {"relatedness": 0.2}, "emotion": {}, "invariants": {},
                       "bond": {"strength": 0.1, "interactions": 3},
                       "growth": {"first_talk": 0, "turns": 1, "last_talk": 0}})
    old = {"first_talk": 0, "turns": 500, "last_talk": 0}
    f_old = D.field({"drives": {"relatedness": 0.2}, "emotion": {}, "invariants": {},
                     "bond": {"strength": 0.6, "interactions": 300}, "growth": old})
    assert f_old["familiarity"] > f_young["familiarity"], (f_young, f_old)

    print("PASS laap-dive 内驱驱动层（PSI-RSI 状态 → 行为参数 → instructions；陪伴账）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
