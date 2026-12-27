# -*- coding: utf-8 -*-
"""LAAP-dive 的内驱驱动层（PSI-RSI 神经动力学 → 这一轮该怎么说）。

为什么有它：以前 session.create.instructions 是一大段写死的人设 prompt（「你是 Aris…用中文口语…一到两句…」）。
那段文案就是"提示词工程"：模型按它说，不是 LAAP 在说。

现在：**不写一句人设**。每轮开始时从 LAAP 活的状态里算出一个「内驱场」：
    drive.json 七条驱动（certainty / competence / autonomy / relatedness / growth / energy / survival）
    unified_needs.json 需求
    emotion_state.json 情绪主调
    invariants.json 自我不变量（identity / doing / with_whom / commitment / emotional_tone）
    relationship_model.json 关系（强度 / 互动次数）
    dive-growth.json 陪伴账（认识几天 / 聊过几轮 → 熟悉度，越用越懂他）
由数值直接推出这一轮的行为约束：字数上限、语气、要不要先回忆、要不要追问。
——文案只是把数字念出来；没有固定人设，没有风格模板。数值变了，说法就变；陪得越久，越熟。

对外：
  snapshot() -> dict         读一遍所有状态（缺文件就跳过，不抛异常）
  field()    -> dict         从状态推出的行为参数
  instruction(extra="") -> str   渲染成 instructions 文本
  bump(user_text, reply) -> dict 聊完一轮：更新陪伴账（天数/轮数/熟悉度）
  laap_ctx() -> str          relay 的 laap_before_turn 认知上下文（45s 缓存，后台线程刷）
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Dict, List

_DRIVES = ("certainty", "competence", "autonomy", "relatedness", "growth", "energy", "survival")
_NEG = {"sadness", "fear", "anger", "disgust", "anxiety", "shame", "loneliness"}
_POS = {"joy", "love", "trust", "anticipation", "gratitude", "pride", "hope"}


# ─────────────────────────── 路径 ───────────────────────────

def _dive_state_dir() -> Path:
    try:
        import laap_dive_paths as P  # noqa: PLC0415
        return P.state_dir()
    except Exception:  # noqa: BLE001
        return Path.home() / ".laap" / "dive"


def _laap_root() -> Path:
    """LAAP 本体在哪儿（安装包的 LAAP_ROOT 是安装目录，那里没有 self_core）。"""
    cands: List[Path] = []
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        _ = S  # 只为触发路径常量
    except Exception:  # noqa: BLE001
        pass
    env = (os.environ.get("LAAP_ROOT") or "").strip()
    if env:
        cands.append(Path(env))
    try:
        import laap_dive_paths as _P  # noqa: PLC0415
        cands.append(_P.laap_root())
    except Exception:  # noqa: BLE001
        pass
    cands.append(Path.home() / ".laap" / "laap")
    for d in cands:
        try:
            if (d / "state" / "self_core" / "drive.json").exists() or (d / "state" / "self_core").is_dir():
                return d
        except Exception:  # noqa: BLE001
            continue
    return cands[0] if cands else Path.home() / ".laap" / "laap"


def _read_json(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


# ─────────────────────────── 陪伴账（养成） ───────────────────────────

def growth_file() -> Path:
    return _dive_state_dir() / "dive-growth.json"


def _seed_from_chatlog() -> Dict[str, Any]:
    """没有陪伴账时，从历史对话账本里种一份（老账不能当第一天）。"""
    try:
        import laap_dive_chatlog as CL  # noqa: PLC0415
        p = CL.LOG_FILE
        first, last, n = 0.0, 0.0, 0
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                ts = float(r.get("ts") or 0)
                if ts:
                    first = ts if (not first or ts < first) else first
                    last = ts if ts > last else last
                if r.get("role") == "user":
                    n += 1
        return {"first_talk": first, "turns": n, "last_talk": last}
    except Exception:  # noqa: BLE001
        return {"first_talk": 0.0, "turns": 0, "last_talk": 0.0}


def growth() -> Dict[str, Any]:
    d = _read_json(growth_file())
    if isinstance(d, dict) and d.get("turns"):
        return {"first_talk": float(d.get("first_talk") or 0.0), "turns": int(d.get("turns") or 0),
                "last_talk": float(d.get("last_talk") or 0.0)}
    return _seed_from_chatlog()


def bump(user_text: str = "", reply_text: str = "") -> Dict[str, Any]:
    """聊完一轮 → 陪伴账 +1 轮。第一次说话就记下起点（越用越久）。"""
    d = growth()
    now = time.time()
    if not d["first_talk"]:
        d["first_talk"] = now
    d["turns"] = int(d["turns"]) + 1
    d["last_talk"] = now
    try:
        p = growth_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return d


# ─────────────────────────── 状态快照 ───────────────────────────

def snapshot() -> Dict[str, Any]:
    root = _laap_root()
    sc = root / "state" / "self_core"
    out: Dict[str, Any] = {"root": str(root), "drives": {}, "needs": {}, "emotion": {}, "invariants": {},
                           "bond": {}, "growth": growth()}

    d = _read_json(sc / "drive.json") or {}
    lv = (d.get("levels") if isinstance(d, dict) else None) or {}
    if isinstance(lv, dict):
        out["drives"] = {k: float(v) for k, v in lv.items() if isinstance(v, (int, float))}
    n = _read_json(sc / "unified_needs.json") or {}
    nl = (n.get("levels") if isinstance(n, dict) else None) or {}
    if isinstance(nl, dict):
        out["needs"] = {k: float(v) for k, v in nl.items() if isinstance(v, (int, float))}
    em = _read_json(root / "aris_brain" / "state" / "hermes_body" / "emotion_state.json") or {}
    if isinstance(em, dict) and em.get("dominant"):
        out["emotion"] = {"dominant": str(em.get("dominant"))}
    inv = _read_json(sc / "invariants.json") or {}
    if isinstance(inv, dict):
        for k, v in inv.items():
            if isinstance(v, dict) and v.get("value") is not None:
                out["invariants"][k] = str(v.get("value"))
    rel = _read_json(root / "state" / "relationship_model.json") or {}
    if isinstance(rel, dict):
        b = rel.get("bond") or {}
        out["bond"] = {"strength": float(b.get("strength") or 0.0), "interactions": int(b.get("interactions") or 0),
                       "since": (rel.get("person") or {}).get("since") or ""}
    return out


def field(snap: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """从状态推这一轮的行为参数（全部由数值算出来，没有常量人设）。"""
    s = snap or snapshot()
    dr = dict(s.get("drives") or {})
    if not dr:
        dr = {k: 0.05 for k in _DRIVES}
    top = max(dr, key=lambda k: dr[k])
    emo = (s.get("emotion") or {}).get("dominant") or ""
    bond = s.get("bond") or {}
    g = s.get("growth") or {}
    now = time.time()
    first = float(g.get("first_talk") or 0)
    days = max(1, int((now - first) // 86400) + 1) if first else 1
    turns = int(g.get("turns") or 0)
    # 熟悉度 0..1：关系强度 + 聊过多少轮 + 认识多久（越用越熟）
    fam = 0.35 * float(bond.get("strength") or 0.0) \
        + 0.35 * (1 - math.exp(-turns / 150.0)) \
        + 0.30 * (1 - math.exp(-days / 30.0))
    fam = max(0.0, min(1.0, fam))
    energy = dr.get("energy", 0.05)
    growth = dr.get("growth", 0.05)
    # 字数上限：熟悉度越高给得越多；growth 想长大也放宽；energy 低就收紧
    depth = int(max(20, min(260, round(24 + 110 * fam + 70 * growth + (0 if energy >= 0.1 else -14)))))

    if emo in _NEG:
        tone = "收着、温和，先接住"
    elif emo in _POS:
        tone = "亮一点、轻快"
    elif top == "competence" or top == "certainty":
        tone = "稳、先给结论"
    else:
        tone = "自然"

    beh: List[str] = []
    if top == "relatedness":
        beh.append("先回应他这个人，再说事")
    elif top in ("competence", "certainty"):
        beh.append("先把事确认准（不确定就说不确定）")
    elif top == "autonomy":
        beh.append("给他选择，不替他决定")
    elif top == "growth":
        beh.append("顺着话多走半步")
    if dr.get("certainty", 0.0) < 0.12:
        beh.append("拿不准的事不硬说")
    if energy < 0.12:
        beh.append("话短")
    if dr.get("autonomy", 1.0) < 0.15:
        beh.append("不自作主张")
    # 要不要先回忆：关系驱动高、或者认识久了
    must_recall = dr.get("relatedness", 0.0) >= 0.30 and fam >= 0.2
    return {"top": top, "drives": dr, "emotion": emo, "bond": bond, "days": days, "turns": turns,
            "familiarity": round(fam, 3), "depth": depth, "tone": tone, "behaviour": beh,
            "must_recall": must_recall}


def instruction(extra: str = "") -> str:
    """把内驱场渲染成 instructions。没有固定人设，只有这一轮从状态里算出来的东西。"""
    s = snapshot()
    f = field(s)
    dr = f["drives"]
    lines: List[str] = []
    lines.append("[LAAP 内驱场] " + " ".join(f"{k}={dr.get(k, 0.0):.2f}" for k in _DRIVES)
                 + f" ｜ 当下最想要：{f['top']}")
    inv = s.get("invariants") or {}
    if inv:
        lines.append("[自我不变量] " + "，".join(f"{k}={v}" for k, v in list(inv.items())[:6]))
    if f["emotion"]:
        lines.append(f"[情绪] {f['emotion']}")
    lines.append(f"[陪伴] 第 {f['days']} 天 · 聊过 {f['turns']} 轮 · 熟悉度 {f['familiarity']:.2f}"
                 f"（关系强度 {f['bond'].get('strength', 0.0):.2f} · 互动 {f['bond'].get('interactions', 0)}）")
    beh = "；".join(f["behaviour"]) if f["behaviour"] else "照常"
    lines.append(f"[这一轮] 不超过 {f['depth']} 字；语气：{f['tone']}；{beh}")
    if f["must_recall"]:
        lines.append("[这一轮] 先想起相关的事再答（memory_recall）。")
    lines.append("[语言] 中文口语；不念 markdown/列表/表情。")
    if extra:
        lines.append(extra)
    return "\n".join(lines)


# ─────────────────────────── LAAP 认知上下文（relay before_turn，缓存） ───────────────────────────

_CTX = {"text": "", "ts": 0.0, "busy": False}
_CTX_TTL = 45.0


def _laap_on(key: str, default: bool = True) -> bool:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return bool((S.load().get("laap") or {}).get(key, default))
    except Exception:  # noqa: BLE001
        return default


def laap_ctx() -> str:
    """relay 的 laap_before_turn 认知上下文：用上一次的，后台线程去换新的（不挡对话）。"""
    if not _laap_on("bridge"):
        return ""
    now = time.time()
    if now - _CTX["ts"] > _CTX_TTL and not _CTX["busy"]:
        _CTX["busy"] = True

        def _work() -> None:
            try:
                import laap_dive_laap as LB  # noqa: PLC0415
                txt = LB.get_bridge().before_turn("", session_id="laap-dive") or ""
                if txt:
                    _CTX["text"] = txt
            except Exception:  # noqa: BLE001
                pass
            finally:
                _CTX["ts"] = time.time()
                _CTX["busy"] = False

        import threading  # noqa: PLC0415
        threading.Thread(target=_work, name="dive-laap-ctx", daemon=True).start()
    return str(_CTX.get("text") or "")
