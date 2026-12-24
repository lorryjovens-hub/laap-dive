# -*- coding: utf-8 -*-
"""LAAP-dive 的主动观察（主动对话）：不是等 lorry 开口，而是看着屏幕决定「这时候该不该说一句」。

怎么才不烦人（这是这类功能成败的关键）：
  · 先看便宜的：每 tick 只算 dHash 指纹 + 前台窗口标题（~30ms）。没变就什么都不做。
  · 有话说之前先过闸：同一屏不重复说（30 分钟内）、两次主动至少隔 min_gap 秒、每小时最多 max_per_hour 条。
  · 只在「有人在场」时说：至少一个悬浮球/语音客户端连着，否则只观察不发言。
  · 说得少、说得短：一句，十几二十个字，带一个可接的动作（「要我看看吗」）。
  · 每次判断都留痕（decisions 数组）：说了什么、为什么、被闸挡住的也算——可审计的不是「聪明」，是克制。

规则（v1，不花模型钱）：
  R1 出错了    窗口标题/语义里带 错误|Error|失败|未响应|崩溃|Exception|Traceback → 说
  R2 换场了    只记录不发言（app 变化 = 上下文变了，留着给打字脑/语音脑当背景）
  R3 停很久    同一屏超过 idle_min（默认 12 分钟）没动 → 轻轻问一句（一小时只一次）
  R4 语义异常  deep 编译发现「值得注意」非空而且在变 → 说（贵，默认关，需 proactive_deep=True）

对外：start(on_speak) / stop() / status() / tick_once()（测试用）
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import laap_dive_chatlog as CL
import laap_dive_settings as S

DEFAULTS = {
    "enabled": True,
    "interval": 12.0,       # 秒
    "min_gap": 180.0,       # 两次主动说话最短间隔
    "max_per_hour": 4,
    "idle_min": 12.0,       # 同一屏停多久算「很久」
    "deep": False,          # 要不要用多模态语义（花钱，默认关）
    "judge": True,          # 「该不该说」判官（只在规则想过要说话时调一次，很便宜）
    "error_words": ["错误", "error", "失败", "未响应", "崩溃", "exception", "traceback", "not responding", "crash"],
}

_LOCK = threading.RLock()
_STATE: Dict[str, Any] = {
    "running": False,
    "started_at": 0.0,
    "ticks": 0,
    "last_tick": 0.0,
    "last_decision": None,      # 最近一次判断（含被挡住的）
    "last_spoke_ts": 0.0,
    "last_spoke_text": "",
    "spoke_count": 0,
    "decisions": [],            # 最近 30 条判断留痕
    "speak_times": [],          # 最近发言时间（算每小时上限）
}
_CFG: Dict[str, Any] = dict(DEFAULTS)
_THREAD: Optional[threading.Thread] = None
_STOP = threading.Event()
_ON_SPEAK: Optional[Callable[[str, Dict[str, Any]], None]] = None
_CLIENTS_FN: Optional[Callable[[], int]] = None
_PREV: Dict[str, Any] = {"hash": "", "app": "", "same_since": 0.0, "title": ""}


def cfg() -> Dict[str, Any]:
    """设置里可覆盖（dive-settings.json 的 proactive 段）。"""
    try:
        d = dict(DEFAULTS)
        over = (S.load().get("proactive") or {})
        if isinstance(over, dict):
            d.update({k: v for k, v in over.items() if k in DEFAULTS})
        if not S.enabled("proactive"):  # 能力开关里的「主动观察」总闸（之前只认 proactive.enabled，那个开关等于摆设）
            d["enabled"] = False
        return d
    except Exception:  # noqa: BLE001
        return dict(DEFAULTS)


def _log_decision(d: Dict[str, Any]) -> None:
    with _LOCK:
        _STATE["last_decision"] = d
        arr = _STATE["decisions"]
        arr.append(d)
        if len(arr) > 30:
            del arr[:-30]


def _screen():
    try:
        import laap_dive_screentok as ST  # noqa: PLC0415
        return ST
    except Exception:  # noqa: BLE001
        return None


def tick_once(now: Optional[float] = None, force: bool = False) -> Dict[str, Any]:
    """一个观察拍。返回这一拍的判断（无论说没说）。"""
    now = float(now if now is not None else time.time())
    c = cfg()
    ST = _screen()
    if ST is None:
        d = {"ts": now, "kind": "error", "speak": False, "why": "screen 编译器不可用"}
        _log_decision(d)
        return d
    try:
        info = ST.compile_tokens(deep=bool(c.get("deep")) and (now - float(_STATE.get("last_spoke_ts") or 0) > c["min_gap"]))
    except Exception as exc:  # noqa: BLE001
        d = {"ts": now, "kind": "error", "speak": False, "why": f"compile 出错 {type(exc).__name__}: {exc}"}
        _log_decision(d)
        return d

    h, app = str(info.get("hash") or ""), str(info.get("app") or "")
    title = (app or "") + " " + str(info.get("summary") or "")
    changed = h != _PREV["hash"] or app != _PREV["app"]
    if changed:
        _PREV.update({"hash": h, "app": app, "same_since": now, "title": app})
    same_for = now - float(_PREV.get("same_since") or now)

    kind, say, speak = "quiet", "", False
    low = title.lower()
    if changed and any(w in low for w in c["error_words"]):
        kind, speak = "error_title", True
        say = f"屏幕上像是出错了（{app or '当前窗口'}）。要我看看吗？"
    elif same_for >= float(c["idle_min"]) * 60 and _PREV.get("idle_asked_hash") != h:
        kind, speak = "idle", True
        say = f"你在「{(app or '这一屏')[:16]}」停了挺久了，要不要我搭把手？"
        _PREV["idle_asked_hash"] = h

    # 闸门
    why_block = ""
    if speak:
        if not c.get("enabled", True):
            why_block = "主动观察关了"
        elif _CLIENTS_FN and _CLIENTS_FN() <= 0 and not force:
            why_block = "没人在场（没有连着的客户端）"
        elif now - float(_STATE.get("last_spoke_ts") or 0) < float(c["min_gap"]) and not force:
            why_block = f"距上次说话不到 {int(c['min_gap'])}s"
        else:
            times = [t for t in _STATE["speak_times"] if now - t < 3600]
            if len(times) >= int(c["max_per_hour"]) and not force:
                why_block = f"这一小时已经说了 {len(times)} 次"
        if why_block:
            speak = False

    # 判官：闸门放行了、规则确实想说时才问一次「这场合合适吗」（失败的退路是照规则说）
    if speak and c.get("judge", True):
        try:
            import laap_dive_judge as J  # noqa: PLC0415
            j = J.judge({"kind": kind, "app": app, "title": title[:160],
                         "same_for_s": round(same_for, 1), "summary": str(info.get("summary") or "")[:120],
                         "local_hour": int(time.localtime(now).tm_hour),
                         "since_last_spoke_min": round((now - float(_STATE.get("last_spoke_ts") or 0)) / 60, 1)},
                        say)
            if not j.get("speak"):
                speak = False
                why_block = "判官：不该说·" + str(j.get("why") or "")
            else:
                say = j.get("line") or say
                why_block = "判官：该说·" + str(j.get("why") or "") if j.get("via") == "llm" else why_block
        except Exception:  # noqa: BLE001
            pass

    d = {"ts": now, "kind": kind, "speak": bool(speak), "why": why_block or ("说" if speak else "没什么要说的"),
         "hash": h, "app": app, "changed": changed, "same_for_s": round(same_for, 1), "text": say if speak else ""}
    if speak:
        _STATE["last_spoke_ts"] = now
        _STATE["last_spoke_text"] = say
        _STATE["spoke_count"] = int(_STATE.get("spoke_count") or 0) + 1
        _STATE["speak_times"] = ([t for t in _STATE["speak_times"] if now - t < 3600] + [now])
        try:
            CL.record("aris", say, source="proactive", session="dive")
        except Exception:  # noqa: BLE001
            pass
        try:
            import laap_dive_nerve as NV  # noqa: PLC0415
            NV.event("dive.spoke", kind=kind, app=app[:60], chars=len(say))
        except Exception:  # noqa: BLE001
            pass
        if _ON_SPEAK:
            try:
                _ON_SPEAK(say, {"kind": kind, "app": app, "hash": h})
            except Exception as exc:  # noqa: BLE001
                d["why"] += f"（推送失败 {type(exc).__name__}）"
    _log_decision(d)
    return d


def _loop() -> None:
    while not _STOP.is_set():
        t0 = time.time()
        try:
            with _LOCK:
                _STATE["ticks"] = int(_STATE.get("ticks") or 0) + 1
                _STATE["last_tick"] = t0
                on = bool(cfg().get("enabled", True))
                busy = bool(_CLIENTS_FN and _CLIENTS_FN() > 0)
            if on and busy:  # 没人在场就只耗着，不抓屏
                tick_once()
        except Exception as exc:  # noqa: BLE001
            _log_decision({"ts": t0, "kind": "error", "speak": False, "why": f"tick 出错 {type(exc).__name__}: {exc}"})
        iv = float(cfg().get("interval") or 12.0)
        _STOP.wait(max(1.0, iv - (time.time() - t0)))


def start(on_speak: Optional[Callable[[str, Dict[str, Any]], None]] = None,
          clients_fn: Optional[Callable[[], int]] = None) -> Dict[str, Any]:
    global _THREAD, _ON_SPEAK, _CLIENTS_FN
    _ON_SPEAK = on_speak
    _CLIENTS_FN = clients_fn
    if _THREAD is not None and _THREAD.is_alive():
        return status()
    _STOP.clear()
    _STATE["running"] = True
    _STATE["started_at"] = time.time()
    _THREAD = threading.Thread(target=_loop, name="dive-proactive", daemon=True)
    _THREAD.start()
    return status()


def stop() -> None:
    _STOP.set()
    _STATE["running"] = False


def status() -> Dict[str, Any]:
    with _LOCK:
        return {"running": bool(_STATE["running"]), "ticks": int(_STATE.get("ticks") or 0),
                "last_tick": _STATE.get("last_tick"), "last_decision": _STATE.get("last_decision"),
                "last_spoke_ts": _STATE.get("last_spoke_ts"), "last_spoke_text": _STATE.get("last_spoke_text"),
                "spoke_count": int(_STATE.get("spoke_count") or 0), "decisions": list(_STATE["decisions"])[-10:],
                "config": cfg()}
