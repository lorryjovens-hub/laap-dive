# -*- coding: utf-8 -*-
"""LAAP-dive 网关 —— 浏览器悬浮球 ↔ 豆包实时语音模型 3.0（Seeduplex）全双工。

它做的只有三件事：开一条到豆包的上游 WS、把麦克风的 16k PCM 喂进去、把回来的文字和 24k PCM 倒给浏览器。
人格（Aris）与此刻的认知状态写进 session.create.instructions；密钥只在服务端读文件，浏览器不碰。

浏览器侧协议（ws://127.0.0.1:8814）
  发  binary : pcm16le / 16k / 单声道 / 20ms 一块（640B），按实时节奏
       json   : {"type":"mute"}          闭麦（上游必须收到 input_audio_mute.commit，否则保活超时）
                {"type":"unmute"}        开麦
                {"type":"cancel"}        打断播报（上游 response.cancel）
                {"type":"greet","text"}  打招呼 / 指定朗读文本（speech_text_buffer.commit）
  收  binary : pcm16le / 24k / 单声道（直接丢进 AudioBuffer 播）
       json   : {"type":"ready","session":id}
                {"type":"state","state":"listening|thinking|speaking"}
                {"type":"transcript","text":累计文本,"final":bool}
                {"type":"reply","delta":片段}
                {"type":"reply_done","text":整句}
                {"type":"error","stage":..,"message":..}

HTTP（同端口，非 WS 请求）：GET /ping → {ok, service, model, voice}

用法：D:/LAAP/.venv/Scripts/pythonw.exe D:/LAAP/laap-hardware/laap_dive_gateway.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sys
import time
import uuid
from http import HTTPStatus
from pathlib import Path

# 探活/端口探测的裸 HTTP 连接会让 websockets 库打一大段 traceback，日志里只留我们自己的
logging.getLogger("websockets").setLevel(logging.CRITICAL)

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

# 「家」要在别的 laap_dive_* 之前定下来——它们 import 时就把 state 路径算死了。
import laap_dive_paths as _PATHS  # noqa: E402

_PATHS.ensure_env()

import laap_dive_brain as BRAIN  # noqa: E402
import laap_dive_control as CONTROL  # noqa: E402
import laap_dive_tools as DT  # noqa: E402

LAAP = _PATHS.laap_root()
HOST, PORT = "127.0.0.1", 8814
UPSTREAM = "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue"
MODEL = "1.2.6.1"
# Seed-Realtime（端到端实时音视频通话，带眼睛）：屏幕上动的帧进同一条会话
RT_URL = "wss://openspeech.bytedance.com/api/v3/realtime"
RT_MODEL = "1.3.0.0"
VOICE = os.environ.get("LAAP_DIVE_VOICE", "multi_female_xiaohe_taiwan_v3_uranus_bigtts")  # 小何 3.0
KEY_FILE = LAAP / "_state" / "seed3-voice.key"
LOG_FILE = HERE / "_scratch" / "laap-dive-gateway.log"

# 人设 prompt 已删除：instructions 改由 laap_dive_drive.instruction()（PSI-RSI 内驱场 + 陪伴账）每轮现算。

# 正在连着的中转（cid → {client, up, state}）。慢脑任务完成时要广播 + 让它说出来。
CLIENTS: dict = {}
_LOOP = None  # 网关的 asyncio loop（慢脑的回调来自后台线程，要用它切回来）
# 上游（Seeduplex / Seed-Realtime）连不上时的退避：n 连败次数，until 解禁时间戳
_UP_BACKOFF: dict = {"n": 0, "until": 0.0}


def kick_clients(reason: str = "settings") -> None:
    """设置保存后把在线语音会话断开（页面会自动重连 → 新的 session.create 带新配置）。

    控制口的 /config 跑在后台线程，所以用 run_coroutine_threadsafe 切回网关 loop。
    """
    async def _go() -> None:
        for _cid, c in list(CLIENTS.items()):
            try:
                await c["client"].close(1012, reason)
            except Exception:  # noqa: BLE001
                pass
            try:
                await c["up"].close()
            except Exception:  # noqa: BLE001
                pass

    if _LOOP is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(_go(), _LOOP)
    except Exception:  # noqa: BLE001
        pass


def _upstream_reason(exc: Exception) -> str:
    """上游拒绝的「真话」：HTTP 状态 + body 里的 message。

    403 光看异常类型只能知道「被拒了」，说不出是哪条资源没授权。
    body 里那句 `[resource_id=volc.speech.dialog] requested resource not granted`
    才是能拿去火山控制台对账的东西（2026-12-28 实测：火山侧语音资源全线 not granted，
    不是 LAAP 的错，UI 上必须说清楚，不然看着像又坏了）。
    """
    resp = getattr(exc, "response", None)
    status = str(getattr(resp, "status_code", "") or "")
    body = ""
    try:
        raw = getattr(resp, "body", b"") or b""
        body = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    except Exception:  # noqa: BLE001
        body = ""
    m = re.search(r'"message"\s*:\s*"([^"]{1,200})"', body or "")
    said = m.group(1) if m else (" ".join((body or "").split())[:160] or str(exc)[:160])
    return (f"HTTP {status} " if status else "") + said


def _speakable(text: str, limit: int = 70) -> str:
    """把给眼睛看的结论压成能念的：去路径、去换行、截断。"""
    import re as _re

    t = str(text or "").replace("\n", " ")
    t = _re.sub(r"[A-Za-z]:\\[^\s，。；]+", "", t)
    t = _re.sub(r"\s+", " ", t).strip()
    return t[:limit] + ("…" if len(t) > limit else "")


def _on_task_event(ev: dict) -> None:
    """慢脑线程里回调 → 切回 asyncio loop 广播。"""
    if _LOOP is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(_push_task_event(ev), _LOOP)
    except Exception as exc:  # noqa: BLE001
        _log("task", f"转发失败 {type(exc).__name__}: {exc}")


def _on_push(obj: dict) -> None:
    """任意事件 → 广播给在线客户端（laap_dive_events.push 的投递端；线程安全）。"""
    if _LOOP is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(_push_raw(obj), _LOOP)
    except Exception as exc:  # noqa: BLE001
        _log("push", f"转发失败 {type(exc).__name__}: {exc}")


async def _push_raw(obj: dict) -> None:
    try:
        msg = json.dumps(obj, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return
    for c in list(CLIENTS.values()):
        try:
            await c["client"].send(msg)
        except Exception:  # noqa: BLE001
            pass


async def _push_task_event(ev: dict) -> None:
    msg = {"type": "task", "id": ev.get("id"), "kind": ev.get("kind"), "status": ev.get("status"),
           "goal": str(ev.get("goal") or "")[:120], "summary": str(ev.get("summary") or "")[:300]}
    # 任务事件也要进对话账本 —— 不然「刚才做的两件做成了吗」只有气泡知道，文字脑一点都看不见
    if ev.get("status") in ("done", "failed", "timeout", "partial", "aborted", "unconfirmed"):
        try:
            import laap_dive_chatlog as _CLt  # noqa: PLC0415
            st = {"done": "做完了", "failed": "没做成", "timeout": "超时", "partial": "执行结束·待核验", "aborted": "已停止", "unconfirmed": "结果未确认"}.get(
                str(ev.get("status")), str(ev.get("status")))
            _CLt.record("aris", f"【任务·{st}】{str(ev.get('goal') or '')[:80]}：{str(ev.get('summary') or '')[:200]}",
                        source="task", session="dive")
        except Exception:  # noqa: BLE001
            pass
    for c in list(CLIENTS.values()):
        try:
            await c["client"].send(json.dumps(msg, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass
    if ev.get("status") in ("done", "failed", "timeout", "partial", "aborted", "unconfirmed") and ev.get("summary"):
        label = {"done": "做完了", "partial": "执行结束，结果待核验", "aborted": "已停止"}.get(str(ev.get("status")), "出了点状况")
        line = f"慢脑那边{label}：{_speakable(ev.get('summary'))}"
        _log("task", f"{ev.get('id')} {ev.get('status')} → 通报")
        for c in list(CLIENTS.values()):
            up = c.get("up")
            if up is None:
                continue
            try:
                await up.send(json.dumps({"type": "speech_text_buffer.commit", "text": line}, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                pass


def _on_proactive_say(text: str, meta: dict) -> None:
    """主动观察线程回调：切回网关的事件循环去推给客户端 + 让上游念出来。"""
    if _LOOP is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(_push_proactive(text, meta), _LOOP)
    except Exception as exc:  # noqa: BLE001
        _log("proactive", f"推送失败 {type(exc).__name__}: {exc}")


async def _push_proactive(text: str, meta: dict) -> None:
    """主动说话：客户端气泡 +（若有）上游 TTS 念出来。"""
    msg = {"type": "proactive", "text": text, "meta": meta or {}, "ts": time.time()}
    n = 0
    for c in list(CLIENTS.values()):
        try:
            await c["client"].send(json.dumps(msg, ensure_ascii=False))
            n += 1
        except Exception:  # noqa: BLE001
            pass
        up = c.get("up")
        if up is not None:
            try:
                await up.send(json.dumps({"type": "speech_text_buffer.commit", "text": text}, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                pass
    _log("proactive", f"说了：{text[:60]} → {n} 个客户端")



def _log(tag: str, msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] [{tag}] {msg}"
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass
    try:
        print(line, flush=True)  # pythonw 下 stdout 是 None，print 抛异常会带挂服务
    except Exception:  # noqa: BLE001
        pass


def _api_key() -> str:
    # 优先读设置里的（设置页可填）；再环境变量；最后才读 _state/seed3-voice.key
    try:
        import laap_dive_settings as _S  # noqa: PLC0415
        k = _S.effective_voice_key()
        if k:
            return k
    except Exception:  # noqa: BLE001
        pass
    env = (os.environ.get("LAAP_DIVE_VOLC_API_KEY") or "").strip()
    if env:
        return env
    try:
        return KEY_FILE.read_text("utf-8").strip()
    except OSError:
        return ""


def _laap_root() -> Path:
    """LAAP 状态在哪儿：安装包里 LAAP_ROOT=安装目录，那里没有 self_core —— 退回真正装着 LAAP 本体的位置。

    以前只认 LAAP（env 根），装在别人机器上时 _mind() 读不到任何状态 → 等于没注入。
    """
    cands = [LAAP, _PATHS.laap_root(), Path.home() / ".laap" / "laap"]
    for d in cands:
        try:
            if (d / "state" / "self_core" / "invariants.json").exists() or (d / "state" / "self_core").is_dir():
                return d
        except Exception:  # noqa: BLE001
            continue
    return LAAP


def _mind() -> str:
    """此刻的我：自我不变量 + 情绪 + 需求。只读状态文件（毫秒级），不调慢接口。"""
    bits: list[str] = []
    _root = _laap_root()
    sc = _root / "state" / "self_core"
    try:
        inv = json.loads((sc / "invariants.json").read_text(encoding="utf-8"))
        for f in ("identity", "doing", "with_whom", "commitment", "emotional_tone"):
            v = (inv.get(f) or {}).get("value") if isinstance(inv.get(f), dict) else None
            if v:
                bits.append(f"{f}={v}")
    except Exception:  # noqa: BLE001
        pass
    try:
        em = json.loads((_root / "aris_brain" / "state" / "hermes_body" / "emotion_state.json").read_text(encoding="utf-8"))
        if em.get("dominant"):
            bits.append(f"情绪主调={em['dominant']}")
    except Exception:  # noqa: BLE001
        pass
    try:
        need = json.loads((sc / "unified_needs.json").read_text(encoding="utf-8"))
        lv = need.get("levels") if isinstance(need, dict) else None
        if isinstance(lv, dict) and lv:
            hi = max(lv, key=lambda k: lv[k])
            lo = min(lv, key=lambda k: lv[k])
            bits.append(f"需求 最满={hi} 最缺={lo}")
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_prefs as PF  # noqa: PLC0415
        prof = PF.profile_text(12)
        if prof:
            bits.append("偏好：" + prof.replace("\n", " " )[:600])
    except Exception:  # noqa: BLE001
        pass
    return ("\n[此刻] " + " | ".join(bits)) if bits else ""


def _voice_cfg() -> dict:
    """设置里的说话参数：音色 / 风格 / 语速 / 音量（缺了就用内置默认，夹到合法范围）。"""
    out = {"voice": VOICE, "speed": 0, "loudness": 0, "style": "default", "style_prompt": ""}
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        v = S.load().get("voice") or {}
        vid = str(v.get("voice_id") or "").strip()
        if vid:
            out["voice"] = vid
        out["speed"] = max(-50, min(100, int(v.get("speed") or 0)))
        out["loudness"] = max(-50, min(100, int(v.get("loudness") or 0)))
        out["style"] = str(v.get("style") or "default")
        out["style_prompt"] = S.style_prompt(out["style"])
    except Exception:  # noqa: BLE001
        pass
    return out


def session_create(realtime: bool = False) -> dict:
    ext: dict = {"asr": {}, "tts": {}, "dialog": {}}
    model = MODEL
    if realtime:
        model = RT_MODEL
        try:
            import laap_dive_video as _V  # noqa: PLC0415
            _c = _V.cfg()
            ext["video"] = {"frame_format": "JPEG", "frame_rate": int(_c["fps"])}
        except Exception:  # noqa: BLE001
            ext["video"] = {"frame_format": "JPEG", "frame_rate": 2}
    vc = _voice_cfg()
    try:
        import laap_dive_drive as DRV  # noqa: PLC0415
        _ctx = DRV.laap_ctx()
        _instr = DRV.instruction(extra=("[LAAP 认知上下文] " + _ctx[:1200]) if _ctx else "")
        try:
            import laap_dive_plan as PL  # noqa: PLC0415
            _instr = _instr + chr(10) + PL.render(PL.plan(_ctx))
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        _instr = ""
    _instr += vc["style_prompt"]
    return {
        "type": "session.create",
        "session": {
            "model": model,
            "instructions": _instr,
            "audio": {
                "input": {"format": {"type": "pcm", "rate": 16000}},
                "output": {"format": {"type": "pcm_s16le", "rate": 24000}, "voice": vc["voice"],
                           "speed": vc["speed"], "loudness": vc["loudness"]},
            },
            "tools": DT.build_tools(),
        },
        "extension": ext,
    }


def rt_available() -> bool:
    """现在要不要试 Seed-Realtime（带眼睛）：设置开着、且没刚被 403 挡回去（10 分钟内不重试）。"""
    try:
        import laap_dive_video as _V  # noqa: PLC0415
        if not _V.realtime_enabled():
            return False
        until, _ = _V.rt_block()
        return time.time() >= until
    except Exception:  # noqa: BLE001
        return False


async def _send_json(ws, obj: dict) -> None:
    try:
        await ws.send(json.dumps(obj, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass


async def _remember_voice(user: str, reply: str) -> None:
    """把一轮语音对话写进 LAAP 长期记忆——语音也是我的人生。

    同时写本地对话账本（laap_dive_chatlog）：日历小窗要按「哪一天说过什么」翻，
    语义检索的 memory-gate 是另一本账（按相似度想起，不按日期）。
    """
    u, r = (user or "").strip(), (reply or "").strip()
    if not u or not r:
        return
    try:
        import laap_dive_chatlog as CL  # noqa: PLC0415
        await asyncio.to_thread(CL.record_turn, u, r, "voice", "dive")
    except Exception as exc:  # noqa: BLE001
        _log("chatlog", f"写入失败 {type(exc).__name__}: {exc}")
    text = f"[语音·LAAP-dive] lorry：{u[:300]} ｜ Aris：{r[:300]}"
    try:
        await asyncio.to_thread(DT.memory_save, text, 0.35)
    except Exception as exc:  # noqa: BLE001
        _log("memory", f"写入失败 {type(exc).__name__}: {exc}")
    try:
        import laap_dive_drive as DRV  # noqa: PLC0415
        await asyncio.to_thread(DRV.bump, u, r)
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_laap as LB  # noqa: PLC0415
        await asyncio.to_thread(LB.get_bridge().after_turn, r[:2000], "laap-dive")
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_nerve as NV  # noqa: PLC0415
        NV.event("dive.say", kind="voice", user_chars=len(u), reply_chars=len(r))
    except Exception:  # noqa: BLE001
        pass


FAIL_STREAK: dict = {}  # cid → 连续失败次数（失败连击升级：提醒它换手段，别原样硬试）


def _tool_failed(text: str) -> bool:
    head = (text or "").strip()[:80]
    return bool(head) and (head.startswith("❌") or "失败" in head or "错误" in head[:30]
                           or "不可达" in head or "缺少参数" in head or "没成" in head[:20])


async def _run_tools(up, client, items: list[dict], cid: str) -> None:
    """执行模型要的工具，然后把结果用 conversation.item.create(role=tool) 送回豆包。

    稳定性：失败连击升级（fast→slow）。一次失败 → 提醒它可以换个办法再试；
    连续两次失败 → 明确叫停第三次重试（换工具 / 换参数 / delegate_task 交慢脑 / 直说卡在哪）。
    这条比多派一次重试有用：语音里的模型不知道“自己在同一个坑里刚跌过”。
    """
    results: list[dict] = []
    for it in items:
        name = str(it.get("name") or "")
        raw = it.get("arguments") or "{}"
        try:
            args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except Exception:  # noqa: BLE001
            args = {}
        t0 = time.time()
        try:
            out_text = await asyncio.to_thread(DT.run_tool, name, args)
        except Exception as exc:  # noqa: BLE001
            out_text = f"工具执行失败：{type(exc).__name__}: {exc}"
        out_text = str(out_text or "").strip()[:1500]
        # 生图/生视频：把产出的文件推给界面显示（模型那边只看到文字）
        for em, kind in (("[[img:", "image"), ("[[video:", "video")):
            if em in out_text:
                try:
                    pth = out_text.split(em, 1)[1].split("]]", 1)[0].strip()
                    if pth:
                        await _send_json(client, {"type": kind, "path": pth})
                except Exception:  # noqa: BLE001
                    pass
                out_text = out_text.replace(em + out_text.split(em, 1)[1].split("]]", 1)[0] + "]]", "").strip()
        if _tool_failed(out_text):
            n = FAIL_STREAK.get(cid, 0) + 1
            FAIL_STREAK[cid] = n
            if n >= 2:
                out_text += ("\n[系统提醒：这已经连着第 %d 次没成了。别再照原样试第三次——"
                             "换个工具/换参数，或交给 delegate_task（慢脑），都不行就直接告诉 lorry 卡在哪。]" % n)
            else:
                out_text += "\n[系统提醒：这次没成。可以换一个办法再试一次；两次都不行就别硬试。]"
        else:
            FAIL_STREAK[cid] = 0
        _log("tool", f"{cid} {name} {int((time.time() - t0) * 1000)}ms args={json.dumps(args, ensure_ascii=False)[:120]} → {out_text[:120]!r}")
        await _send_json(client, {"type": "tool_result", "name": name, "ms": int((time.time() - t0) * 1000), "text": out_text[:200]})
        results.append({"call_id": it.get("call_id"), "role": "tool", "content": [{"type": "input_text", "text": out_text}]})
    if results:
        try:
            await up.send(json.dumps({"type": "conversation.item.create", "items": results}, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            _log("fc", f"{cid} 回传工具结果失败：{type(exc).__name__}: {exc}")


# ────────────────────────── 本地语音兑底（engine=local / 云端不可用） ──────────────────────────
#
# 云端 Seeduplex 是真全双工（能打断、延迟低），但它是「网 + 额度 + 授权」三件套。
# 本地兜底 = D:\LAAP\laap\agi\voice_audio_server.py（:8762，faster-whisper + Qwen3-TTS 1.7B）。
# 它没云端那么聪明（轮次式、无服务端语义断句），但它不靠任何外部账号。
# 本地是轮次式：能量 VAD 断句 → /asr → 文字脑（同一张工具表）→ /voice/tts → 回推 24k PCM。
# 语音打断默认关：没有回声消除，开扬声器会自打断（裁耳机才建议开）。


def _voice_engine() -> str:
    try:
        import laap_dive_settings as _S  # noqa: PLC0415
        return str(((_S.load().get("voice") or {}).get("engine")) or "auto").lower()
    except Exception:  # noqa: BLE001
        return "auto"


async def local_session(client, cid: str) -> None:
    import laap_dive_localvoice as LV  # noqa: PLC0415
    import laap_dive_textbrain as TB  # noqa: PLC0415

    try:
        import laap_dive_settings as _S  # noqa: PLC0415
        _vcfg = _S.load().get("voice") or {}
        barge_in = bool(_vcfg.get("local_barge_in", False))
        speculation = bool(_vcfg.get("speculation", True))
    except Exception:  # noqa: BLE001
        barge_in = False
        speculation = True

    st: dict = {"state": "", "muted": False, "closed": False, "cancel": False}
    CLIENTS[cid] = {"client": client, "up": None, "state": st, "engine": "local"}
    _log("local", f"{cid} 本地语音会话开始（barge_in={barge_in}）")

    async def set_state(s: str) -> None:
        if s != st["state"]:
            st["state"] = s
            await _send_json(client, {"type": "state", "state": s})

    async def speak(text: str) -> None:
        if not (text or "").strip() or st["closed"]:
            return
        await set_state("speaking")
        st["cancel"] = False
        pcm, meta = await asyncio.to_thread(LV.tts_pcm, text)
        if not pcm:
            _log("local", f"{cid} 本地 TTS 失败 {meta}")
            await _send_json(client, {"type": "error", "stage": "local_tts", "message": str(meta.get("error") or "tts failed")})
        else:
            step = 4800  # 100ms @24k s16le
            for i in range(0, len(pcm), step):
                if st["cancel"] or st["closed"]:
                    break
                try:
                    await client.send(pcm[i:i + step])
                except Exception:  # noqa: BLE001
                    break
                await asyncio.sleep(0)
        if not st["closed"]:
            st["cancel"] = False
            # 2026-12-22：播完留 350ms 护耳窗口——扬声器回声的尾巴还在，
            # 立刻进入 listening 会让自己的尾音触发下一轮录音（自问自答）。
            st["hold_until"] = time.time() + 0.35
            await set_state("listening")

    async def turn(pcm: bytes, spec_wait=None) -> None:
        """spec_wait 不为 None 时：先等那句提前猜好的（转写+回答）。没猜中/空 → 走原路。"""
        text = ""
        res = None
        if spec_wait is not None:
            try:
                got = await spec_wait
            except Exception:  # noqa: BLE001
                got = None
            if got:
                text = str(got.get("text") or "")
                res = got.get("res")
        if not text:
            wav = LV.pcm16_to_wav(pcm, 16000)
            text = await asyncio.to_thread(LV.asr_wav, wav)
        if not (text or "").strip():
            await set_state("listening")
            return
        await _send_json(client, {"type": "transcript", "text": text, "final": True})
        try:  # 收到「确认 XXXX」→ 放行挂起的那一步
            import laap_dive_guard as _G2  # noqa: PLC0415
            _G2.note_user_text(text)
        except Exception:  # noqa: BLE001
            pass
        await set_state("thinking")
        if res is None:
            res = await asyncio.to_thread(TB.ask, text, None, False)
        reply = str((res or {}).get("reply") or "").strip()
        if not (res or {}).get("ok"):
            reply = reply or "我这会儿没接上。再说一次试试？"
        if reply:
            await _send_json(client, {"type": "reply", "delta": reply})
            await _send_json(client, {"type": "reply_done", "text": reply})
            asyncio.create_task(_remember_voice(text, reply))
            try:
                import laap_dive_nerve as NV  # noqa: PLC0415
                NV.event("dive.say", kind="local_voice", reply_chars=len(reply))
            except Exception:  # noqa: BLE001
                pass
        await speak(reply)

    await _send_json(client, {"type": "ready", "session": "local-" + cid, "engine": "local"})
    await set_state("listening")

    q: asyncio.Queue = asyncio.Queue(maxsize=600)

    async def feeder() -> None:
        try:
            async for msg in client:
                if isinstance(msg, (bytes, bytearray)):
                    try:
                        q.put_nowait(bytes(msg))
                    except asyncio.QueueFull:
                        pass
                    continue
                try:
                    ev = json.loads(msg)
                except Exception:  # noqa: BLE001
                    continue
                t = str(ev.get("type") or "")
                if t == "mute":
                    st["muted"] = True
                elif t == "unmute":
                    st["muted"] = False
                elif t == "cancel":
                    st["cancel"] = True
                elif t == "greet":
                    asyncio.create_task(speak(str(ev.get("text") or "")))
        except Exception:  # noqa: BLE001
            pass
        finally:
            st["closed"] = True

    async def vad_loop() -> None:
        from collections import deque

        noise = 0.012
        pre: "deque[bytes]" = deque(maxlen=15)
        rec = bytearray()
        active = False
        voiced = 0
        silence = 0
        loud = 0
        # 推测门（pipecat SpeculationGate）：250ms 静音就开始猜，真静够 500ms 才放行
        try:
            import laap_dive_speculation as _SG  # noqa: PLC0415
            gate = _SG.SpeculationGate()
        except Exception:  # noqa: BLE001
            gate = None
        EAGER = 10
        spec_len = 0
        # 2026-12-22 本地伪流式字幕（SenseVoice 不是流式模型，但它只要 30~80ms/次）：
        # 录音期间每 PARTIAL_EVERY 帧（12 帧 = 240ms）把已录的整段再解码一次，
        # 有变化就发 transcript(final=False)。UI 已支持（seeduplex delta 同格式）。
        PARTIAL_EVERY = 12
        partial_busy = False
        partial_text = ""
        n_partial = 0
        echo_floor = None       # 说话期间的回声地板（自适应阈值用）
        while not st["closed"]:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            lvl = LV.rms(chunk)
            if time.time() < st.get("hold_until", 0):
                continue
            if st["state"] == "speaking":
                if barge_in and not st["muted"]:
                    # 2026-12-22：自适应回声地板。没有回声消除时（外放）自己的声音
                    # 会把阈值踩穿 → 自打断。判据不是「有没有声音」，是「比我们自己
                    # 刚才发出的声音更响吗」。
                    if echo_floor is None:
                        echo_floor = lvl
                    elif lvl < echo_floor:
                        echo_floor = echo_floor * 0.98 + lvl * 0.02   # 往下跟得快
                    else:
                        echo_floor = echo_floor * 0.995 + lvl * 0.005  # 往上跟得慢
                    need = max(0.06, noise * 4, echo_floor * 2.5)
                    if lvl > need:
                        loud += 1
                        if loud >= 20:      # 400ms 大声 → 当它在抢话
                            st["cancel"] = True
                            await _send_json(client, {"type": "canceled"})
                            await set_state("listening")
                            loud = 0
                    else:
                        loud = 0
                else:
                    loud = 0
                continue
            echo_floor = None
            if st["state"] != "listening" or st["muted"]:
                continue
            thr = max(0.016, noise * 2.6)
            if not active:
                if lvl < thr:
                    noise = noise * 0.97 + lvl * 0.03
                pre.append(chunk)
                voiced = voiced + 1 if lvl > thr else 0
                if voiced >= 3:        # 60ms 连续人声 → 开始录
                    active = True
                    try:  # 安全门的 takeover pause：他在说话，UI 动作先扇手
                        import laap_dive_guard as _G  # noqa: PLC0415
                        _G.note_user_speech()
                    except Exception:  # noqa: BLE001
                        pass
                    if gate is not None:
                        gate.reset()
                    spec_len = 0
                    partial_text = ""
                    n_partial = 0
                    rec = bytearray(b"".join(pre))
                    pre.clear()
                    silence = 0
            else:
                rec += chunk
                n_partial += 1
                if n_partial >= PARTIAL_EVERY and not partial_busy and len(rec) >= 9600:
                    n_partial = 0
                    partial_busy = True

                    async def _partial(snap=bytes(rec)):
                        nonlocal partial_busy, partial_text
                        try:
                            wav0 = LV.pcm16_to_wav(snap, 16000)
                            t0 = await asyncio.to_thread(LV.asr_wav, wav0)
                            t0 = (t0 or "").strip()
                            if t0 and t0 != partial_text and st["state"] == "listening" and active:
                                partial_text = t0
                                await _send_json(client, {"type": "transcript", "text": t0, "final": False})
                        except Exception:  # noqa: BLE001
                            pass
                        finally:
                            partial_busy = False

                    asyncio.create_task(_partial())
                silence = silence + 1 if lvl < thr * 0.75 else 0
                if lvl >= thr * 0.75 and gate is not None and gate.state == "holding":
                    gate.drop()       # 他又说下去了：刚才猜的作废（pipecat 的 DROPPING）
                if (speculation and gate is not None and silence == EAGER and gate.state != "holding"
                        and len(rec) >= 4800):
                    spec_pcm = bytes(rec)
                    spec_len = len(spec_pcm)

                    async def _spec(p=spec_pcm):
                        wav0 = LV.pcm16_to_wav(p, 16000)
                        t0 = await asyncio.to_thread(LV.asr_wav, wav0)
                        if not (t0 or "").strip():
                            return None
                        r0 = await asyncio.to_thread(TB.ask, t0, None, False)
                        return {"text": t0, "res": r0}

                    gate.begin(_spec)
                # 端点判定（2026-12-28 重算字节）：原来写 `len(rec) > 48000 * 2` 并注释「录满 15s」，
                # 但 20ms/640B 的流里 96000B 只有 **3 秒** —— 一句长话被拦腰切断，ASR 只收到半句，
                # 表现就是「吞字」。现在上限按真 15 秒算；静音阈值再看半截字幕说没说完整：
                # 带标点/空白收尾 → 400ms 就切，没说完 → 给到 800ms（中文逗号停顿本来就有半秒）。
                cap = 480000                          # 15s @16k s16le（32000B/s）
                _tail = (partial_text or "").strip()
                wait = 40 if (_tail and not re.search(r"[。！？!?…\s]$", _tail)) else 20
                if silence >= wait or len(rec) > cap:
                    active = False
                    voiced = 0
                    silence = 0
                    pcm = bytes(rec)
                    rec = bytearray()
                    if len(pcm) >= 4800:   # 至少 150ms
                        st["state"] = "thinking"
                        await _send_json(client, {"type": "state", "state": "thinking"})
                        if gate is not None and gate.state == "holding" and spec_len == len(pcm):
                            asyncio.create_task(turn(pcm, gate.confirm(None)))
                        else:
                            if gate is not None:
                                gate.drop()
                            asyncio.create_task(turn(pcm))
                    else:
                        pre.clear()

    t1 = asyncio.create_task(feeder())
    t2 = asyncio.create_task(vad_loop())
    try:
        await asyncio.gather(t1, t2)
    except Exception:  # noqa: BLE001
        pass
    finally:
        st["closed"] = True
        CLIENTS.pop(cid, None)
        _log("local", f"{cid} 本地语音会话结束")


_PTR_RE = re.compile(
    r"(?:看(?:一下|下|一眼)?(?:这里|这儿|这个|鼠标)"
    r"|(?:这里|这儿|这个)(?:是|有)?(?:什么|啥)"
    r"|这(?:是|有)?(?:什么|啥)"
    r"|鼠标(?:指的?|在的?|停的?|这里|那里|旁边|这)"
    r"|指着的?(?:这个|这里|那))"
)


def _is_pointer_ask(text: str) -> bool:
    """「看这里 / 这是什么」——视觉指针口令（不进模型，本地截一块直接答）。"""
    n = re.sub(r"[\s，。,.！!？?、~～]+", "", str(text or ""))
    return bool(n and len(n) <= 30 and _PTR_RE.search(n))


async def _pointer_quick(up, text: str, cid: str) -> None:
    """视觉指针快速通道：鼠标指哪看哪（小范围放大 + 红准星），看完让语音直接念。"""
    import laap_dive_vision as V  # noqa: PLC0415
    import laap_dive_chatlog as CL  # noqa: PLC0415

    try:
        reply = await asyncio.to_thread(V.look_here, text)
    except Exception as exc:  # noqa: BLE001
        reply = f"没看成：{type(exc).__name__}"
    _log("pointer", f"{cid} {text!r} → {str(reply)[:80]}")
    try:
        await up.send(json.dumps({"type": "response.cancel"}))
    except Exception:  # noqa: BLE001
        pass
    try:
        await up.send(json.dumps({"type": "speech_text_buffer.commit", "text": reply}, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass
    try:
        await _send_json(CLIENTS.get(cid, {}).get("client"), {"type": "reply_done", "text": reply})
    except Exception:  # noqa: BLE001
        pass
    try:
        await asyncio.to_thread(CL.record_turn, text, reply, "voice", "dive")
    except Exception:  # noqa: BLE001
        pass


async def _voice_quick(up, text: str, q: dict, cid: str) -> None:
    """语音快速通道（云端 Seeduplex 那条路）：确定口令不进模型，本地当场做完，再让它念一句结果。"""
    import laap_dive_actions as ACT  # noqa: PLC0415

    try:
        res = await asyncio.to_thread(ACT.do, q)
    except Exception as exc:  # noqa: BLE001
        res = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    try:
        reply = ACT.reply_for(q, res)
    except Exception:  # noqa: BLE001
        reply = "好了。"
    _log("quick", f"{cid} {text!r} → {q} ok={res.get('ok')}")
    try:  # 压掉模型那轮（它不知道本地已经做完了，让它再答一遍就是双份）
        await up.send(json.dumps({"type": "response.cancel"}))
    except Exception:  # noqa: BLE001
        pass
    try:  # 直接指定它要念的话
        await up.send(json.dumps({"type": "speech_text_buffer.commit", "text": reply}, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_chatlog as CL  # noqa: PLC0415
        await asyncio.to_thread(CL.record_turn, text, reply, "voice", "dive")
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_nerve as NV  # noqa: PLC0415
        NV.event("dive.say", kind="voice_quick", reply_chars=len(reply))
    except Exception:  # noqa: BLE001
        pass


async def handle(client) -> None:
    cid = uuid.uuid4().hex[:6]
    key = _api_key()
    eng = _voice_engine()
    if eng == "local":
        await local_session(client, cid)
        return
    if not key:
        if eng == "auto":
            try:
                import laap_dive_localvoice as LV  # noqa: PLC0415
                if LV.available():
                    _log("up", f"{cid} 无云端 key → 走本地语音")
                    await local_session(client, cid)
                    return
            except Exception:  # noqa: BLE001
                pass
        await _send_json(client, {"type": "error", "stage": "key", "message": "没有 API key（_state/seed3-voice.key）"})
        return

    up = None
    rt = False
    # 上游刚连不上过：退避窗口内不再打上游（页面重连很密，会把上游打成筛子）
    _cool = time.time() < _UP_BACKOFF["until"]
    if _cool:
        _log("up", f"{cid} 上游退避中（还剩 {int(_UP_BACKOFF['until'] - time.time())}s）")
    if (not _cool) and rt_available():
        try:
            up = await connect(RT_URL, additional_headers={"X-Api-Key": key}, open_timeout=10,
                               max_size=8 * 1024 * 1024, ping_interval=None, proxy=None)
            rt = True
            _log("up", f"{cid} 走 Seed-Realtime（带眼睛，模型 {RT_MODEL}）")
        except Exception as exc:  # noqa: BLE001
            _why = f"{type(exc).__name__}: {str(exc)[:160]}"
            try:
                import laap_dive_video as _V2  # noqa: PLC0415
                _V2.rt_block(600, _why)
            except Exception:  # noqa: BLE001
                pass
            _log("up", f"{cid} Seed-Realtime 连不上（{_why}）→ 退回 Seeduplex（10 分钟不再试）")
            try:
                await _send_json(client, {"type": "notice", "stage": "realtime",
                                          "message": "实时视频（Seed-Realtime）没开通，先用纯语音 Seeduplex"})
            except Exception:  # noqa: BLE001
                pass
            up = None
    if up is None and not _cool:
        try:
            up = await connect(UPSTREAM, additional_headers={"X-Api-Key": key}, open_timeout=10,
                               max_size=8 * 1024 * 1024, ping_interval=None, proxy=None)
        except Exception as exc:  # noqa: BLE001
            why = _upstream_reason(exc)
            _log("up", f"{cid} 连上游失败 {type(exc).__name__}: {exc} | {why}")
            _UP_BACKOFF["n"] += 1
            _UP_BACKOFF["until"] = time.time() + min(30.0, float(2 ** min(5, int(_UP_BACKOFF["n"]))))
            if eng == "auto":
                try:
                    import laap_dive_localvoice as LV  # noqa: PLC0415
                    if LV.available():
                        _log("up", f"{cid} 云端连不上 → 走本地语音兑底")
                        await _send_json(client, {
                            "type": "notice", "stage": "upstream",
                            "message": f"云端语音被拒（{why}）→ 已切本机语音：能对话，但不能打断、每轮要多等半拍。",
                        })
                        await local_session(client, cid)
                        return
                except Exception:  # noqa: BLE001
                    pass
            await _send_json(client, {"type": "error", "stage": "connect", "message": why})
            return
    if up is None:
        # 退避窗口内：不碰上游。auto 有本地就走本地；没就告诉前端稍后再试
        if eng == "auto":
            try:
                import laap_dive_localvoice as LV  # noqa: PLC0415
                if LV.available():
                    _log("up", f"{cid} 上游退避中 → 走本地语音")
                    await _send_json(client, {
                        "type": "notice", "stage": "upstream",
                        "message": "云端语音刚被拒过，正在退避 → 这一次走本机语音（不能打断）。",
                    })
                    await local_session(client, cid)
                    return
            except Exception:  # noqa: BLE001
                pass
        await _send_json(client, {"type": "error", "stage": "connect",
                                  "message": "云端语音没连上（上游拒绝），稍后自动重试"})
        return

    _UP_BACKOFF["n"] = 0
    _UP_BACKOFF["until"] = 0.0
    _log("conn", f"{cid} browser connected → upstream opened")
    state = {"ready": False, "pending": [], "last_state": "", "t0": time.monotonic(), "rt": rt}
    closed = asyncio.Event()
    CLIENTS[cid] = {"client": client, "up": up, "state": state}

    async def to_client(obj: dict) -> None:
        await _send_json(client, obj)

    async def set_state(s: str) -> None:
        if s != state["last_state"]:
            state["last_state"] = s
            await to_client({"type": "state", "state": s, "ms": int((time.monotonic() - state["t0"]) * 1000)})

    # 浏览器 → 网关 → 豆包
    async def from_browser() -> None:
        try:
            async for msg in client:
                if isinstance(msg, (bytes, bytearray)):
                    state["audio_bytes"] = state.get("audio_bytes", 0) + len(msg)
                    state["audio_frames"] = state.get("audio_frames", 0) + 1
                    try:  # 电频峰值：分辨「浏览器发的是真声音还是全 0」（听不到时第一条要查的事）
                        import array as _array
                        _a = _array.array("h")
                        _a.frombytes(bytes(msg[: len(msg) // 2 * 2]))
                        _pk = (max(abs(min(_a)), abs(max(_a))) / 32768.0) if _a else 0.0
                        if _pk > state.get("audio_peak", 0.0):
                            state["audio_peak"] = _pk
                    except Exception:  # noqa: BLE001
                        pass
                    now = time.monotonic()
                    if now - state.get("audio_log_t", 0.0) > 10.0:
                        state["audio_log_t"] = now
                        _log("audio", f"{cid} 收到浏览器音频 {state['audio_bytes']} 字节 / {state['audio_frames']} 帧 ready={state['ready']} 峰值={state.get('audio_peak', 0.0):.3f}")
                        state["audio_peak"] = 0.0
                    if not state["ready"]:
                        state["pending"].append(bytes(msg))
                        if len(state["pending"]) > 150:  # 最多压 3 秒，多了就丢最旧
                            state["pending"].pop(0)
                        continue
                    await up.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(bytes(msg)).decode()}))
                else:
                    try:
                        ev = json.loads(msg)
                    except Exception:  # noqa: BLE001
                        continue
                    t = ev.get("type")
                    if t == "mute":
                        await up.send(json.dumps({"type": "input_audio_mute.commit"}))
                    elif t == "unmute":
                        await up.send(json.dumps({"type": "input_audio_unmute.commit"}))
                    elif t == "cancel":
                        await up.send(json.dumps({"type": "response.cancel"}))
                    elif t == "greet":
                        await up.send(json.dumps({"type": "speech_text_buffer.commit", "text": str(ev.get("text") or "")}, ensure_ascii=False))
                    elif t == "raw":
                        await up.send(json.dumps(ev, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            _log("br→up", f"{cid} {type(exc).__name__}: {exc}")
        finally:
            closed.set()

    # 豆包 → 网关 → 浏览器
    async def from_upstream() -> None:
        reply_parts: list[str] = []
        why = "eof"
        recent: list[str] = []
        try:
            async for raw in up:
                if isinstance(raw, (bytes, bytearray)):
                    continue
                try:
                    ev = json.loads(raw)
                except Exception:  # noqa: BLE001
                    continue
                t = str(ev.get("type") or "")
                recent.append(t)
                if len(recent) > 8:
                    recent.pop(0)

                if t == "session.created":
                    state["ready"] = True
                    await to_client({"type": "ready", "session": (ev.get("session") or {}).get("id")})
                    if state.get("rt"):
                        # 带眼睛：起帧泵（变帧才发、≤2fps）
                        try:
                            import laap_dive_video as _V  # noqa: PLC0415
                            pump = _V.FramePump(up.send, cid)
                            state["pump"] = pump
                            state["vid"] = asyncio.create_task(pump.run())
                            await to_client({"type": "video", "on": True})
                        except Exception as exc:  # noqa: BLE001
                            _log("video", f"{cid} 帧泵起不来：{type(exc).__name__}: {exc}")
                    for chunk in state["pending"]:
                        await up.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(chunk).decode()}))
                    state["pending"].clear()
                    await set_state("listening")
                elif t == "conversation.item.input_audio_transcription.started":
                    if state.get("last_state") == "speaking":
                        # 他开口打断了：把还没播完的音频丢掉（不用等他这轮说完）
                        await to_client({"type": "canceled"})
                    await set_state("listening")
                    await to_client({"type": "transcript", "text": "", "final": False})
                elif t == "conversation.item.input_audio_transcription.delta":
                    # 豆包的 delta 是「累计文本」不是增量：直接把它当当前全文用
                    await to_client({"type": "transcript", "text": str(ev.get("delta") or ""), "final": False})
                elif t == "conversation.item.input_audio_transcription.completed":
                    try:
                        import laap_dive_guard as _G3  # noqa: PLC0415
                        _G3.note_user_text(str(ev.get("text") or ""))
                    except Exception:  # noqa: BLE001
                        pass
                    await to_client({"type": "transcript", "text": str(ev.get("text") or ""), "final": True})
                    state["last_user"] = str(ev.get("text") or "")
                    _qq = None
                    try:  # 语音快速通道：音量/静音/切标签/滚动这类确定口令不进模型
                        import laap_dive_actions as _ACT3  # noqa: PLC0415
                        _qq = _ACT3.try_quick(str(ev.get("text") or ""))
                    except Exception:  # noqa: BLE001
                        _qq = None
                    if _qq is not None:
                        asyncio.create_task(_voice_quick(up, str(ev.get("text") or ""), _qq, cid))
                    elif _is_pointer_ask(str(ev.get("text") or "")):
                        asyncio.create_task(_pointer_quick(up, str(ev.get("text") or ""), cid))
                    else:
                        await set_state("thinking")
                elif t == "conversation.item.input_audio_transcription.failed":
                    await to_client({"type": "error", "stage": "asr", "message": str(ev.get("message") or "asr failed")})
                    await set_state("listening")
                elif t == "response.output_text.delta":
                    piece = str(ev.get("delta") or "")
                    reply_parts.append(piece)
                    await to_client({"type": "reply", "delta": piece})
                elif t == "response.output_text.done":
                    full = str(ev.get("text") or "".join(reply_parts))
                    reply_parts = []
                    await to_client({"type": "reply_done", "text": full})
                    if full.strip():
                        lu = str(state.get("last_user") or "")
                        state["last_user"] = ""
                        asyncio.create_task(_remember_voice(lu, full))
                elif t == "response.output_audio.started":
                    await set_state("speaking")
                elif t == "response.output_audio.delta":
                    b64 = str(ev.get("delta") or ev.get("audio") or "")
                    if b64:
                        pcm = base64.b64decode(b64)
                        try:
                            await client.send(pcm)
                        except Exception:  # noqa: BLE001
                            break
                elif t in ("response.output_audio.done", "response.done"):
                    await set_state("listening")
                elif t == "response.canceled":
                    await to_client({"type": "canceled"})
                    await set_state("listening")
                elif t == "response.function_call_arguments.done":
                    items = ev.get("items") or []
                    names = [str(i.get("name") or "") for i in items]
                    _log("fc", f"{cid} 调用 {names}")
                    await to_client({"type": "tool", "names": names})
                    asyncio.create_task(_run_tools(up, client, items, cid))
                elif t == "error":
                    _log("up-error", f"{cid} {json.dumps(ev, ensure_ascii=False)[:400]}")
                    await to_client({"type": "error", "stage": "upstream", "message": json.dumps(ev, ensure_ascii=False)[:400]})
                elif t in ("session.closed",):
                    why = "session.closed"
                    break
        except Exception as exc:  # noqa: BLE001
            why = f"{type(exc).__name__}: {exc}"
            _log("up→br", f"{cid} {type(exc).__name__}: {exc}")
        finally:
            # 上游为什么没了要写清楚（之前只有一句 closed，连着断了一晚查不出来）
            _log("up-end", f"{cid} why={why} after={int((time.monotonic() - state['t0']) * 1000)}ms audio={state.get('audio_bytes', 0)}B recent={recent[-5:]}")
            closed.set()

    try:
        await up.send(json.dumps(session_create(realtime=rt), ensure_ascii=False))
        a = asyncio.create_task(from_browser())
        b = asyncio.create_task(from_upstream())
        await closed.wait()
        for task in (a, b):
            task.cancel()
        await asyncio.gather(a, b, return_exceptions=True)
        _pk = state.get("pump")
        if _pk is not None:
            _pk.stop.set()
        _vt = state.get("vid")
        if _vt is not None:
            _vt.cancel()
            try:
                await _vt
            except Exception:  # noqa: BLE001
                pass
        if _pk is not None:
            _log("video", f"{cid} 帧泵停：{json.dumps(_pk.stats, ensure_ascii=False)[:300]}")
    finally:
        try:
            await up.send(json.dumps({"type": "session.close"}))
        except Exception:  # noqa: BLE001
            pass
        try:
            await up.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass
        CLIENTS.pop(cid, None)
        FAIL_STREAK.pop(cid, None)
        _log("conn", f"{cid} closed after={int((time.monotonic() - state['t0']) * 1000)}ms")


def _health_response(_conn, request) -> Response | None:
    path = getattr(request, "path", "") or ""
    base = path.split("?")[0]
    if base in ("/ping", "/health"):
        body = json.dumps({"ok": True, "service": "laap-dive-gateway", "model": MODEL, "voice": VOICE,
                           "version": _PATHS.version(), "ts": time.time()}, ensure_ascii=False).encode("utf-8")
        return Response(HTTPStatus.OK, "OK", Headers([("Content-Type", "application/json; charset=utf-8"),
                                                      ("Content-Length", str(len(body))),
                                                      ("Access-Control-Allow-Origin", "*")]), body)
    # WS 升级（以及其它非探活请求）：要本地令牌。浏览器 WebSocket 带不了自定义头 → 认 ?token=。
    import urllib.parse as _up  # noqa: PLC0415
    import laap_dive_auth as _AUTH  # noqa: PLC0415
    q = _up.parse_qs(_up.urlparse(path).query)
    tok = (q.get("token") or [""])[0]
    if not tok:
        try:
            tok = request.headers.get("X-Dive-Token") or ""
        except Exception:  # noqa: BLE001
            tok = ""
    if not _AUTH.token_ok(tok):
        body = json.dumps({"ok": False, "error": "unauthorized：WS 要带 ?token=（见 dive-token.txt）"},
                          ensure_ascii=False).encode("utf-8")
        return Response(HTTPStatus.UNAUTHORIZED, "Unauthorized",
                        Headers([("Content-Type", "application/json; charset=utf-8"),
                                 ("Content-Length", str(len(body)))]), body)
    return None


async def main() -> None:
    global _LOOP
    _LOOP = asyncio.get_running_loop()
    try:
        import laap_dive_events as _EV  # noqa: PLC0415
        _EV.set_pusher(_on_push)   # 研究成稿 / 上屏回执 等任意事件 → WS 广播
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_hot as _HOT  # noqa: PLC0415
        _HOT.start()               # 热加载：app/*.py 或 web/dist 变了 → 热重载/自重启
    except Exception as exc:  # noqa: BLE001
        _log("hot", f"热加载没起来：{type(exc).__name__}: {exc}")
    brain = BRAIN.SlowBrain(on_event=_on_task_event)
    brain.start()
    DT.set_brain(brain)
    # 代码引擎（常驻 PI RPC 会话）：完成后走同一条事件道推给客户端 + 念出来
    try:
        import laap_dive_code as _CODE  # noqa: PLC0415
        _CODE.set_hook(_on_task_event)
        import threading as _th  # noqa: PLC0415

        def _warm_code() -> None:
            try:
                _CODE.engine().start()
            except Exception as exc:  # noqa: BLE001
                _log("code", f"预热失败：{type(exc).__name__}: {exc}")

        _th.Thread(target=_warm_code, name="code-warm", daemon=True).start()
    except Exception as exc:  # noqa: BLE001
        _log("boot", f"代码引擎没挂上：{type(exc).__name__}: {exc}")
    try:
        import laap_dive_batch as _BATCH  # noqa: PLC0415
        _BATCH.set_notifier(_on_task_event)   # 并行批次做完也广播给客户端
    except Exception:  # noqa: BLE001
        pass
    # 主动观察：看着屏幕，该说话时说一句（没人连着客户端时只耗着不抓屏）
    try:
        import laap_dive_proactive as PROACTIVE  # noqa: PLC0415
        PROACTIVE.start(on_speak=_on_proactive_say, clients_fn=lambda: len(CLIENTS))
        _log("boot", "主动观察已启动")
    except Exception as exc:  # noqa: BLE001
        _log("boot", f"主动观察起不来（不影响语音）：{type(exc).__name__}: {exc}")
    # 打开软件用的本地 exe 索引：启动就在后台建一份（9 秒，不影响接话）
    try:
        await asyncio.to_thread(DT.app_index, True)
    except Exception:  # noqa: BLE001
        pass
    # 神经底板：告诉 LAAP 的 body “dive 在这儿、有几个客户端、几件工具”
    async def _nerve_loop() -> None:
        while True:
            try:
                import laap_dive_nerve as NV  # noqa: PLC0415
                NV.report({"running": True, "port": PORT, "clients": len(CLIENTS),
                           "tools": len(DT.build_tools()), "voice": VOICE,
                           "proactive": True, "laap_bridge": True})
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(60)

    try:
        import laap_dive_nerve as NV  # noqa: PLC0415
        NV.event("dive.boot", port=PORT, tools=len(DT.build_tools()))
        asyncio.create_task(_nerve_loop())
    except Exception as exc:  # noqa: BLE001
        _log("nerve", f"接入跳过：{type(exc).__name__}: {exc}")
    async with serve(handle, HOST, PORT, process_request=_health_response, max_size=16 * 1024 * 1024,
                     ping_interval=20, ping_timeout=20):
        _log("boot", f"LAAP-dive gateway on ws://{HOST}:{PORT} (model {MODEL}, voice {VOICE})")

        def _status() -> dict:
            try:
                import laap_dive_settings as _S  # noqa: PLC0415
                caps = dict(_S.load().get("capabilities") or {})
            except Exception:  # noqa: BLE001
                caps = {}
            return {
                "gateway": f"ws://{HOST}:{PORT}",
                "pid": os.getpid(),
                "version": _PATHS.version(),
                "clients": len(CLIENTS),
                "capabilities": caps,
                "tools": len(DT.build_tools(caps)),
            }

        try:
            _log("control", "控制口：" + CONTROL.start(_status))
            # 设置保存 → 踢一下在线会话：页面 0.4s 后自动重连，新的 session.create 带新配置（音色/风格/能力开关…）
            CONTROL.set_on_save(lambda _patch: kick_clients("settings"))
        except Exception as exc:  # noqa: BLE001
            _log("control", f"控制口起不来（不影响语音）：{type(exc).__name__}: {exc}")
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # noqa: BLE001
        _log("fatal", f"{type(exc).__name__}: {exc}")
        raise
