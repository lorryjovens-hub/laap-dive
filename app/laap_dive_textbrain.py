# -*- coding: utf-8 -*-
"""LAAP-dive 的文字对话脑：打字进去 → 同一个我（带工具）答出来。

以前打字那条路是「哑」的：页面 defaultReply 只会回一句「我开着语音通道呢——直接说话，我听着。」
声音走 Seeduplex 全双工，文字没有大脑。这里补上：复用同一张工具表（laap_dive_tools），
用同一把 key（设置里的视觉模型 = DeepSeek），跑一个小的 function-calling 循环。

  ask("现在几点了，帮我看看屏幕") → {"ok": True, "reply": "...", "tools": ["see_screen"], "ms": 1234}

一轮对话（用户一句 + 回答）会写进 chatlog（source=typed），日历里就是打字来源的那条。
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

import requests

import laap_dive_chatlog as CL
import laap_dive_settings as S

# 同一轮里可以并发跑的只读工具（有副作用的绝不入内：并发点两下会打架）
_PARALLEL_OK = {
    "web_search", "memory_recall", "screen_tokens", "screen_snapshot", "screen_annotate",
    "see_screen", "see_camera", "see_image", "browser_read", "browser_look",
    "task_status", "list_recipes", "laap_tool_search", "skill_route", "skill_read",
    "search_skills", "read_skill", "google_search", "web_fetch", "recall",
}

MAX_ROUNDS = 6
TIMEOUT = 60
BUDGET_S = 50.0       # 一轮打字对话的总预算（超了就直接用「不再调工具」收尾）
TOOL_TIMEOUT = 25.0   # 单个工具的等待上限（ask_hana 这种会阻塞的不能拖死一轮）

# 人设 prompt 已删除：system 由 laap_dive_drive.instruction() 现算。


def _cfgs() -> List[Dict[str, str]]:
    """五角色路由的 brain 候选链（借 DeskDive RoutePlan）：本机 qwen4 → 设置里的 → 云端备胎。"""
    try:
        import laap_dive_roles as RL  # noqa: PLC0415
        cs = RL.candidates("brain")
        if cs:
            return cs
    except Exception:  # noqa: BLE001
        pass
    d = S.load()
    v = d.get("vision") or {}
    return [{"role": "brain", "source": "legacy",
             "base": str(v.get("base") or "https://api.deepseek.com/v1").rstrip("/"),
             "model": str(v.get("model") or "deepseek-flash"),
             "api_key": S.effective_vision_key()}]


def _cfg() -> tuple[str, str, str]:
    """兼容旧调用：返回最优候选的 (base, model, key)。"""
    c = _cfgs()[0]
    return c["base"], c["model"], c.get("api_key") or ""


def _openai_tools() -> List[Dict[str, Any]]:
    """Seeduplex 的扁平工具表 → OpenAI chat.completions 的形状。"""
    try:
        import laap_dive_tools as DT  # noqa: PLC0415
        raw = DT.build_tools()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for t in raw:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        out.append({"type": "function", "function": {
            "name": t["name"], "description": t.get("description") or "",
            "parameters": t.get("parameters") or {"type": "object", "properties": {}}}})
    return out


def ask(text: str, history: Optional[List[Dict[str, str]]] = None, record: bool = True,
        clip: bool = False) -> Dict[str, Any]:
    t0 = time.time()
    deadline = t0 + BUDGET_S
    q = (text or "").strip()
    if not q:
        return {"ok": False, "reply": "", "error": "空消息"}
    # 安全门挂起的「确认 XXXX」：先把它执行了（不用再问模型）
    try:
        import laap_dive_guard as _G0  # noqa: PLC0415
        _pend = _G0.take_confirm(q)
        if _pend:
            import laap_dive_tools as _DT0  # noqa: PLC0415
            outs = []
            for it in _pend:
                try:
                    outs.append(str(_DT0.run_tool(it["tool"], it.get("args") or {}))[:400])
                except Exception as exc:  # noqa: BLE001
                    outs.append(f"出错：{type(exc).__name__}: {exc}")
            r = "好，做了：" + "；".join(outs)
            if record:
                try:
                    CL.record_turn(q, r, source="typed", session="dive")
                except Exception:  # noqa: BLE001
                    pass
            return {"ok": True, "reply": r, "tools": [p["tool"] for p in _pend],
                    "ms": int((time.time() - t0) * 1000), "model": "confirm"}
    except Exception:  # noqa: BLE001
        pass
    # 本地快捷动作快速通道（不问模型，毫秒级）：调音量 / 静音 / 切标签 / 缩放 / 滚动 / 播放暂停…
    # 端口与口令来自 DeepDive 的 quick-actions.ps1（MIT），见 laap_dive_actions.py。
    try:
        import laap_dive_actions as _ACT  # noqa: PLC0415
        _q = _ACT.try_quick(q)
        if _q is not None:
            _res = _ACT.do(_q)
            r = _ACT.reply_for(_q, _res)
            if record:
                try:
                    CL.record_turn(q, r, source="typed", session="dive")
                except Exception:  # noqa: BLE001
                    pass
            return {"ok": bool(_res.get("ok")), "reply": r, "tools": ["quick_local"],
                    "ms": int((time.time() - t0) * 1000), "model": "quick"}
    except Exception:  # noqa: BLE001
        pass
    # 学过的技能（自动归纳出来的配方）：一句话命中就照模板重放——不问模型、毫秒级
    try:
        import laap_dive_skills as _SK  # noqa: PLC0415
        _hit = _SK.try_apply(q)
        if _hit:
            _r = str(_hit.get("reply") or "")
            if record:
                try:
                    CL.record_turn(q, _r, source="typed", session="dive")
                except Exception:  # noqa: BLE001
                    pass
            return {"ok": True, "reply": _r, "tools": _hit.get("tools") or [],
                    "ms": int((time.time() - t0) * 1000), "model": "skill"}
    except Exception:  # noqa: BLE001
        pass
    cands = _cfgs()
    if not cands:
        return {"ok": False, "reply": "没有一个模型路线可用（设置里没填 key，本机 Ollama 也没起），我这边文字脑起不来。",
                "error": "no_model"}
    ci = 0
    base, model, key = cands[0]["base"], cands[0]["model"], cands[0].get("api_key") or ""

    import concurrent.futures as _cf  # noqa: PLC0415

    import laap_dive_tools as DT  # noqa: PLC0415
    tools = _openai_tools()
    try:
        import laap_dive_drive as _DRV  # noqa: PLC0415
        _sys = _DRV.instruction()
        try:
            import laap_dive_plan as _PL  # noqa: PLC0415
            _plan = _PL.plan()
            _sys = _sys + chr(10) + _PL.render(_plan)
        except Exception:  # noqa: BLE001
            _plan = {}
    except Exception:  # noqa: BLE001
        _sys = "中文口语回答。"
        _plan = {}
    _temp = float(_plan.get("temperature", 0.5)) if isinstance(_plan, dict) else 0.5
    msgs: List[Dict[str, Any]] = [{"role": "system", "content": _sys}]
    # 给一点此刻上下文：屏幕线索（便宜的那份——只取标题+token 摘要，不现抓）
    ctx = _context_line()
    if ctx:
        msgs.append({"role": "system", "content": ctx})
    # 短期记忆：最近说过的话 + 最近的任务结果（同一本对话账本；不然「刚才那两件做成了吗」它真不知道）
    try:
        _rb = _recent_block()
        if _rb:
            msgs.append({"role": "system", "content": _rb})
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_prefs as PF  # noqa: PLC0415
        prof = PF.profile_text() if _laap_on("prefs") else ""
        if prof:
            msgs.append({"role": "system", "content": prof})
    except Exception:  # noqa: BLE001
        pass
    for h in (history or [])[-8:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            msgs.append({"role": h["role"], "content": str(h["content"])[:1500]})
    msgs.append({"role": "user", "content": q[:2000]})

    used: List[str] = []
    traj: List[Dict[str, Any]] = []
    reply = ""
    err = ""
    pool = _cf.ThreadPoolExecutor(max_workers=4, thread_name_prefix="dive-tool")

    def _call(body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """按候选链往下试：这个模型不在/余额不够/连不上 → 换下一个。"""
        nonlocal err, ci, base, model, key
        while ci < len(cands):
            b = dict(body)
            b["model"] = model
            try:
                r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key},
                                  json=b, timeout=TIMEOUT)
            except Exception as exc:  # noqa: BLE001
                err = f"{cands[ci]['source']}:{model} {type(exc).__name__}: {exc}"
                ci += 1
                if ci < len(cands):
                    base, model, key = cands[ci]["base"], cands[ci]["model"], cands[ci].get("api_key") or ""
                continue
            if r.status_code == 200:
                d = r.json()
                return ((d.get("choices") or [{}])[0]).get("message") or {}
            err = f"{cands[ci]['source']}:{model} 返回 {r.status_code}: {r.text[:160]}"
            # 400 是请求自己的问题，换模型也会 400——别乱切；其余（404/402/401/5xx/429）换下一个
            if r.status_code == 400:
                return None
            ci += 1
            if ci < len(cands):
                base, model, key = cands[ci]["base"], cands[ci]["model"], cands[ci].get("api_key") or ""
        return None

    try:
        for _ in range(MAX_ROUNDS):
            if time.time() > deadline:
                err = err or "这轮话说得太久，先给你能给的"
                break
            body: Dict[str, Any] = {"model": model, "messages": msgs, "temperature": _temp, "max_tokens": 2400}
            if tools:
                body["tools"] = tools
                body["tool_choice"] = "auto"
            m = _call(body)
            if m is None:
                break
            calls = m.get("tool_calls") or []
            if calls:
                msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
                parsed = []
                for c in calls:
                    fn = (c.get("function") or {})
                    name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except Exception:  # noqa: BLE001
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    parsed.append((c, name, args))

                def _emit(c, name, out):
                    msgs.append({"role": "tool", "tool_call_id": c.get("id") or name,
                                 "content": str(out or "").strip()[:1500]})

                # 同一轮多个调用：互不相干的只读工具 **并发** 跑（一次同时做几件事）；
                # 有动手的（点/打/开/跑命令）就顺序来 —— 并发点两下会打架。
                try:
                    for _c, _n, _a in parsed:
                        traj.append({"name": _n, "args": _a})
                except Exception:  # noqa: BLE001
                    pass
                can_parallel = (len(parsed) >= 2 and all(n in _PARALLEL_OK for _, n, _ in parsed)
                                and time.time() < deadline)
                if can_parallel:
                    for c, name, _a in parsed:
                        used.append(name)
                    futs = [(c, name, pool.submit(DT.run_tool, name, args)) for c, name, args in parsed]
                    for c, name, fut in futs:
                        try:
                            out = fut.result(timeout=TOOL_TIMEOUT)
                        except _cf.TimeoutError:
                            out = f"工具 {name} 超过 {int(TOOL_TIMEOUT)} 秒还没回，先不等了。"
                        except Exception as exc:  # noqa: BLE001
                            out = f"工具出错：{type(exc).__name__}: {exc}"
                        _emit(c, name, out)
                else:
                    for c, name, args in parsed:
                        used.append(name)
                        if time.time() > deadline:
                            out = "（这轮时间用完，工具没跑）"
                        else:
                            try:
                                out = pool.submit(DT.run_tool, name, args).result(timeout=TOOL_TIMEOUT)
                            except _cf.TimeoutError:
                                out = f"工具 {name} 超过 {int(TOOL_TIMEOUT)} 秒还没回，先不等了。"
                            except Exception as exc:  # noqa: BLE001
                                out = f"工具出错：{type(exc).__name__}: {exc}"
                        _emit(c, name, out)
                continue
            reply = str(m.get("content") or "").strip()
            break
        if not reply:
            # 工具调了好几轮还没开口（或超时）：强制它不调工具，直接给结论
            msgs.append({"role": "user", "content": "（系统）现在用两三句话直接给结论，不要再调用工具。"})
            m = _call({"model": model, "messages": msgs, "temperature": 0.4, "max_tokens": 1600})
            if m is not None:
                reply = str(m.get("content") or "").strip()
    finally:
        pool.shutdown(wait=False)

    failed = not reply
    if failed:
        reply = "我这会儿没接上（" + (err or "模型没回话") + "）。再说一次试试？"
    # 多模态：工具里带着的 [[img:路径]] / [[video:路径]] 扒出来 → 结果里给 media 列表（对话框直接渲染），正文里抹掉标记
    media: List[Dict[str, str]] = []
    if not failed:
        import re as _re  # noqa: PLC0415
        for m in _re.finditer(r"\[\[(img|video):([^\]]+)\]\]", reply):
            kind = "image" if m.group(1) == "img" else "video"
            media.append({"kind": kind, "path": m.group(2).strip()})
        if media:
            reply = _re.sub(r"\s*\[\[(?:img|video):[^\]]+\]\]", "", reply).strip()
        # 「回复附录音」：把这句话合成一段 wav 当媒体返回（设置里默认关，单次可用 clip=True）
        if clip:
            try:
                import laap_dive_localvoice as LV  # noqa: PLC0415
                pcm, _meta = LV.tts_pcm(reply[:400])
                if pcm:
                    wav = LV.pcm16_to_wav(pcm, 24000)
                    import laap_dive_gen as _GEN  # noqa: PLC0415
                    _GEN.GEN_DIR.mkdir(parents=True, exist_ok=True)
                    p = _GEN.GEN_DIR / ("clip-" + time.strftime("%m%d-%H%M%S") + ".wav")
                    p.write_bytes(wav)
                    media.append({"kind": "audio", "path": str(p)})
            except Exception as exc:  # noqa: BLE001
                err = err or f"clip: {type(exc).__name__}"
    ms = int((time.time() - t0) * 1000)
    if (not failed) and traj:
        # 技能自增长：把这条成功轨迹（≥2 步）归纳成带槽位的配方
        try:
            import laap_dive_skills as _SK2  # noqa: PLC0415
            _SK2.observe(q, traj, True)
        except Exception:  # noqa: BLE001
            pass
    if record and not failed:
        try:
            CL.record_turn(q, reply, source="typed", session="dive")
        except Exception:  # noqa: BLE001
            pass
        try:
            import laap_dive_drive as _DRV2  # noqa: PLC0415
            _DRV2.bump(q, reply)
        except Exception:  # noqa: BLE001
            pass
        try:
            import laap_dive_nerve as NV  # noqa: PLC0415
            NV.event("dive.say", kind="typed", tools=len(used), ms=ms, reply_chars=len(reply))
        except Exception:  # noqa: BLE001
            pass
        _post_turn_async(q, reply)
    return {"ok": (not failed), "reply": reply, "tools": used, "ms": ms,
            "model": model, "error": err, "media": media}


def _recent_block(n: int = 12) -> str:
    """最近发生过的事——文字脑的短期记忆（对话 + 任务结果 + 主动说话，都在这本账里）。"""
    lines: List[str] = []
    try:
        import laap_dive_chatlog as CL  # noqa: PLC0415
        for r in CL.recent(n):
            who = "lorry" if r.get("role") == "user" else "你"
            src = {"voice": "语音", "typed": "打字", "proactive": "主动", "task": "任务"}.get(
                str(r.get("source")), str(r.get("source")))
            t = str(r.get("text") or "").replace("\n", " ")[:140]
            lines.append("- " + str(r.get("time") or "")[:5] + " " + who + "（" + src + "）：" + t)
    except Exception:  # noqa: BLE001
        pass
    if not lines:
        return ""
    return "[最近发生过的事 · 你的短期记忆（真的发生过，别说不记得）]" + chr(10) + chr(10).join(lines)


def _context_line() -> str:
    """塞给文字脑的「此刻」——只用手上已有的、便宜的东西，不去现抓屏幕（贵）。"""
    bits: List[str] = []
    try:
        wk = "日一二三四五六"[int(time.strftime("%w"))]
        bits.append("现在=" + time.strftime("%Y-%m-%d %H:%M") + "（周" + wk + "）")
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_screentok as ST  # noqa: PLC0415
        last = ST.last_tokens()
        if last:
            bits.append("此刻屏幕（最近一次编译）：" + str(last.get("summary") or "")[:400])
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_proactive as PR  # noqa: PLC0415
        st = PR.status()
        if st.get("last_decision"):
            bits.append(f"主动观察在跑：最近一次判断={st.get('last_decision')}")
    except Exception:  # noqa: BLE001
        pass
    out = ("上下文：" + "；".join(bits)) if bits else ""
    laap = _laap_ctx()
    if laap:
        out += "\n[LAAP 认知上下文·来自认知引擎，只作背景，不要背出来]\n" + laap[:1800]
    return out


# ────────────── LAAP 认知上下文（后台刷新，不阻塞本轮） ──────────────

_LAAP = {"text": "", "ts": 0.0, "busy": False, "tries": 0}
_LAAP_TTL = 45.0


def _laap_on(key: str, default: bool = True) -> bool:
    try:
        import laap_dive_settings as _S  # noqa: PLC0415
        return bool((_S.load().get("laap") or {}).get(key, default))
    except Exception:  # noqa: BLE001
        return default


def _laap_ctx() -> str:
    """relay 的 laap_before_turn 约 4~9s（引擎侧缓存重建）——不能挡在对话前面，
    所以正在说话的这一轮用上一次拿到的，后台线程去换新的。第一轮没有就空着。"""
    if not _laap_on("bridge"):
        return ""
    now = time.time()
    st = _LAAP
    if (now - st["ts"] > _LAAP_TTL) and not st["busy"] and st.get("tries", 0) < 200:
        st["busy"] = True

        def _work() -> None:
            try:
                import laap_dive_laap as LB  # noqa: PLC0415
                txt = LB.get_bridge().before_turn("", session_id="laap-dive") or ""
                if txt:
                    st["text"] = txt
                st["ts"] = time.time()
            except Exception:  # noqa: BLE001
                st["ts"] = time.time()
            finally:
                st["busy"] = False
                st["tries"] = 0

        st["tries"] = st.get("tries", 0) + 1
        threading.Thread(target=_work, name="dive-laap-ctx", daemon=True).start()
    return str(st.get("text") or "")


def _post_turn_async(q: str, reply: str) -> None:
    """一轮说完之后：① 告诉 LAAP 引擎（after_turn，学习闭环） ② 看看要不要提炼 lorry 的偏好。
    都是后台的，失败绝不往用户面前报。"""
    def _work() -> None:
        if _laap_on("bridge"):
            try:
                import laap_dive_laap as LB  # noqa: PLC0415
                LB.get_bridge().after_turn(reply[:2000], session_id="laap-dive")
            except Exception:  # noqa: BLE001
                pass
        if _laap_on("prefs"):
            try:
                import laap_dive_prefs as PF  # noqa: PLC0415
                PF.maybe_extract()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_work, name="dive-post-turn", daemon=True).start()
