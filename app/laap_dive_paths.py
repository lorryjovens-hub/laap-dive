# -*- coding: utf-8 -*-
"""LAAP-dive 的「家」——状态、设置、账本放哪，只由这里说了算。

为什么要有这个模块：
  同一个 dive 有三条入口——独立安装包（dist/laap-dive）、内嵌在 LAAP-lumen 里、
  直接跑 app 里的脚本。以前每个模块各自算 `HERE/"_state"`，于是同一天里
  出现了三本 chat-log（dist 里 512 条、lumen 的 laap-hardware 里 10 条、
  app/_state 里还有一份），同一句话在 A 处说过、B 处的日历翻不到。

现在只有一处：`%USERPROFILE%/.laap/dive`（LAAP 的按用户状态目录，跟 ~/.laap/sessions 同级）。
  · 独立包拷到另一台机器：那里没有 ~/.laap/dive 就新建，并从包里的 _state/dive-settings.json
    把默认设置（含密钥）种一份过去——换机器不用重填。
  · 测试 / 隔离：设 LAAP_DIVE_STATE_DIR=<临时目录> 即可，一行环境变量全隔离。

入口处调一次 ensure_env()，其余模块照旧读环境变量（LAAP_DIVE_SETTINGS 等），
不用逐个改。已经显式设过的环境变量不覆盖（测试要的就是覆盖）。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

APP = Path(__file__).resolve().parent
_PACK_ROOT = APP.parent            # 独立包根 / 仓库根（两者布局相同：<root>/app）


def version() -> str:
    """产品版本号（仓库根 / 包根的 VERSION 文件，一行）。"""
    for cand in (APP.parent / "VERSION", APP.parent.parent / "VERSION"):
        try:
            v = cand.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            if v:
                return v
        except Exception:  # noqa: BLE001
            continue
    return "0.0.0"


def state_dir() -> Path:
    """共享家。env 优先（测试 / 隔离），否则 ~/.laap/dive。"""
    env = os.environ.get("LAAP_DIVE_STATE_DIR", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".laap" / "dive"


_LAAP_MARKS = (("state", "self_core"), ("laap-nerve",), ("state", "memory_gate"), ("laap",))


def _looks_like_laap(p: Path) -> bool:
    """像不像 LAAP 本体（而不是安装包自己的目录）。"""
    try:
        return any((p.joinpath(*m)).is_dir() for m in _LAAP_MARKS)
    except OSError:
        return False


def laap_root() -> Path:
    """LAAP 本体在哪儿（共享 key / 模型 / 记忆门 / self_core 用）。

    以前各模块写死 `D:\\LAAP` —— 别人的机器上没这个盘，一切跟 LAAP 本体有关的回退都会走错。
    现在：env LAAP_ROOT（得像个 LAAP 本体）→ 仓库上一级 → ~/LAAP → ~/.laap/laap → D:/LAAP（存在才用）
    → 都没有就回 env 或 ~/.laap。找不到也不会炸，调用方自己看 exists。
    """
    env = (os.environ.get("LAAP_ROOT") or "").strip()
    if env and _looks_like_laap(Path(env)):
        return Path(env)
    here = Path(__file__).resolve()
    cands: list[Path] = []
    if len(here.parents) > 2:
        cands.append(here.parents[2])
    cands += [Path.home() / "LAAP", Path.home() / ".laap" / "laap", Path("D:/LAAP")]
    for c in cands:
        if _looks_like_laap(c):
            return c
    return Path(env) if env else (Path.home() / ".laap")


def derived(d: Path) -> dict:
    """一个 state 目录派生出的全部路径（环境变量名 → 路径）。单一出处，别处不许再拼。"""
    return {
        "LAAP_DIVE_STATE_DIR": d,
        "LAAP_DIVE_SETTINGS": d / "dive-settings.json",
        "LAAP_DIVE_CHATLOG": d / "chat-log.jsonl",
        "LAAP_DIVE_TASKS": d / "dive-tasks",
        "LAAP_DIVE_WORK": d / "dive-workspace",
        "LAAP_DIVE_RECIPES": d / "dive-recipes.json",
        "LAAP_DIVE_GEN_DIR": d / "dive-generated",
        "LAAP_DIVE_SHOT_DIR": d / "dive-shots",
        "LAAP_DIVE_HANA_SESSION": d / "dive-hana-session.json",
        "LAAP_DIVE_SKILLS": d / "dive-skills.json",
        "LAAP_DIVE_APP_INDEX": d / "dive-app-index.json",
    }


def _seed_settings(d: Path) -> None:
    """共享家还没有设置、而包里带了一份时，种过去（含 key，换机器不用重填）。"""
    target = Path(os.environ.get("LAAP_DIVE_SETTINGS") or (d / "dive-settings.json"))
    if target.exists():
        return
    for cand in (_PACK_ROOT / "_state" / "dive-settings.json", APP / "_state" / "dive-settings.json"):
        try:
            if cand.exists() and cand.resolve() != target.resolve():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cand, target)
                return
        except OSError:
            continue


def ensure_env() -> Path:
    """入口处调一次：补齐派生路径的环境变量（已有的不覆盖），把家建出来。"""
    d = state_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    for k, v in derived(d).items():
        os.environ.setdefault(k, str(v))
    _seed_settings(d)
    return d
