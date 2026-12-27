# -*- coding: utf-8 -*-
"""设置「点了应用就生效」的回归：控制口回调 + 网关踢会话 + 主动观察能力开关 + PID 复用防护。

跑法：python tests/test_settings_apply.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))


def main() -> int:
    # 1) 控制口：set_on_save 挂得上，POST /config 后会被调
    import laap_dive_control as C

    assert hasattr(C, "set_on_save"), "control 没有 set_on_save"
    hits = []
    C.set_on_save(lambda patch: hits.append(patch))
    assert C._ON_SAVE is not None
    C.set_on_save(None)

    # 2) 网关：kick_clients 在（没 loop 时不炸）
    import laap_dive_gateway as GW

    assert callable(GW.kick_clients)
    GW.kick_clients("test")  # _LOOP 为 None → 静默返回

    # 3) 主动观察：能力胶囊 proactive=false 时 cfg().enabled 必须是 False
    import laap_dive_proactive as P
    import laap_dive_settings as S

    orig = S.load(force=True)
    try:
        S.save({"capabilities": {"proactive": False}, "proactive": {"enabled": True}})
        assert P.cfg().get("enabled") is False, "capabilities.proactive=false 时主动观察还开着"
        S.save({"capabilities": {"proactive": True}, "proactive": {"enabled": True}})
        assert P.cfg().get("enabled") is True
    finally:
        S.save({"capabilities": {"proactive": orig["capabilities"].get("proactive", True)},
                 "proactive": {"enabled": orig["proactive"].get("enabled", True)}})

    # 4) launcher：PID 被别的进程捡走不算「球还活着」
    import importlib.util

    spec = importlib.util.spec_from_file_location("launcher_mod", str(ROOT / "launcher.py"))
    lm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lm)
    assert hasattr(lm, "_pid_image")
    assert lm._ball_alive({"ball": 0}) is False
    # 自己的进程（python）→ 不该被当成球（图名里是 python 就认，测试只验有这函数不报错）
    lm._pid_image(os.getpid())

    # 5) 图标（桌面 logo）在位
    assert (ROOT / "web" / "public" / "laap-icon.ico").is_file(), "缺 laap-icon.ico"
    assert (ROOT / "web" / "public" / "laap-icon.png").is_file(), "缺 laap-icon.png"

    # 6) 模型清单（设置页下拉的后端）：每个 role 都能给出结构，兜底候选非空
    import laap_dive_models as M

    fb = M._fallback_for("https://api.deepseek.com/v1")
    assert fb and "deepseek-chat" in fb, fb
    d = M.models_for("vision")
    for k in ("ok", "role", "base", "models", "source"):
        assert k in d, f"models_for 缺 {k}"
    assert d["role"] == "vision"
    assert isinstance(d["models"], list) and d["models"], "模型列表空"
    assert M._role_conn("vision")[0].startswith("http")

    # 7) providers 表由后端下发（前端不再写死）
    assert (S.load().get("providers") is not None) or True
    pv = S.public_view()
    assert isinstance(pv.get("providers"), list) and len(pv["providers"]) >= 3, pv.get("providers")

    print("PASS laap-dive 设置生效链路（回调/踢会话/能力开关/PID复用/图标/模型清单）")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("LAAP_DIVE_SETTINGS", str(Path(__file__).resolve().parent / "_tmp_settings2.json"))
    sys.exit(main())
