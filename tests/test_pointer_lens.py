# -*- coding: utf-8 -*-
"""视觉指针（look_here）+ 说话风格/音色设置 的回归测试。

跑法：python tests/test_pointer_lens.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


def main() -> int:
    ok = 0

    # 1) 工具表：look_here 在、归 vision 能力管
    import laap_dive_tools as DT

    names = [t.get("name") for t in DT.TOOLS]
    assert "look_here" in names, "look_here 没进 TOOLS"
    ok += 1
    assert DT.TOOL_CAPABILITY.get("look_here") == "vision", DT.TOOL_CAPABILITY.get("look_here")
    ok += 1
    on = [t["name"] for t in DT.build_tools({"vision": True})]
    off = [t["name"] for t in DT.build_tools({"vision": False})]
    assert "look_here" in on and "look_here" not in off, "vision 关掉后 look_here 还出得来"
    ok += 1
    assert "look_here" in DT._DISPATCH, "look_here 没接进 _DISPATCH"
    ok += 1

    # 2) 语音口令：看这里 / 这是什么 → 走视觉指针；别的话不要误判
    import laap_dive_gateway as GW

    for yes in ("看这里", "看一下这里", "这是什么", "这个是什么", "看鼠标", "鼠标指的这个是啥"):
        assert GW._is_pointer_ask(yes), f"该判成视觉指针：{yes}"
    for no in ("帮我写个脚本", "打开微信", "把音量调高一点", "今天天气怎么样"):
        assert not GW._is_pointer_ask(no), f"不该判成视觉指针：{no}"
    ok += 1

    # 3) 说话参数：音色 / 风格 / 语速 / 音量进 session.create
    import laap_dive_settings as S

    sc = GW.session_create()
    au = sc["session"]["audio"]["output"]
    assert au.get("voice"), "session.create 没带音色"
    assert "speed" in au and "loudness" in au, "session.create 缺 speed/loudness"
    ok += 1
    pv = S.public_view()
    v = pv.get("voice") or {}
    for k in ("voice_id", "style", "speed", "loudness", "voices", "styles"):
        assert k in v, f"public_view.voice 缺 {k}"
    assert len(v["styles"]) >= 3 and v["styles"][0]["id"] == "default", v["styles"]
    ok += 1
    assert S.style_prompt("gentle").startswith("\n[说话风格]"), S.style_prompt("gentle")
    assert S.style_prompt("default") == "" and S.style_prompt("不认识") == ""
    ok += 1

    # 4) 视觉指针：光标坐标拿得到（Windows 上）；模块入口在
    import laap_dive_vision as V

    pos, err = V.cursor_pos()
    assert pos is not None and len(pos) == 2, f"拿不到光标位置：{err}"
    ok += 1
    assert callable(V.look_here), "look_here 不在 laap_dive_vision"
    ok += 1

    print(f"PASS laap_dive 视觉指针 + 音色/风格设置（{ok} 组断言）")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("LAAP_DIVE_SETTINGS", str(Path(__file__).resolve().parent / "_tmp_settings.json"))
    sys.exit(main())
