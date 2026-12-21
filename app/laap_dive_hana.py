# -*- coding: utf-8 -*-
"""LAAP-dive ↔ HanaAgent：在 Hana 里「开一个会话」问一句话，拿回它的整句回答。

为什么要它：语音那个模型（Seeduplex）是"基础语音模型"，它没有我的记忆与意识。
HanaAgent 里的 aris 有（记忆、工具、认知上下文）——这条路就是把问题递给那个 aris：
  HTTP POST /api/sessions/new  → 新建一个会话（thinkingLevel=low，6 秒左右能答）
  WS   /ws  发 {"type":"prompt",...} → 收 text_delta … 直到 stream_turn_end
会话 persist 在 `_state/dive-hana-session.json`，下一次接着同一个会话说（有上下文）。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import requests
from websockets.sync.client import connect

import laap_dive_settings as S

HERE = Path(__file__).resolve().parent
SESSION_FILE = Path(os.environ.get("LAAP_DIVE_HANA_SESSION") or (HERE / "_state" / "dive-hana-session.json"))


def _load_sess() -> Optional[dict]:
    try:
        d = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        if d.get("sessionId") and d.get("path"):
            return d
    except Exception:  # noqa: BLE001
        pass
    return None


def _save_sess(d: dict) -> None:
    try:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        SESSION_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _new_session(base: str, h: dict, thinking: str = "low") -> Optional[dict]:
    try:
        r = requests.post(base + "/api/sessions/new", headers={**h, "Content-Type": "application/json"},
                          json={"thinkingLevel": thinking}, timeout=20)
        d = r.json()
        if d.get("sessionId") and d.get("path"):
            return {"sessionId": d["sessionId"], "path": d["path"], "created": time.time()}
    except Exception:  # noqa: BLE001
        pass
    return None


def ask(text: str, timeout: float = 150.0, fresh: bool = False, thinking: str = "low") -> tuple[bool, str]:
    """在 Hana 里问一句。返回 (成功?, 回答)。失败时第二项是原因。"""
    q = str(text or "").strip()
    if not q:
        return False, "问题为空。"
    base, tok = S.effective_hana()
    if not base or not tok:
        return False, "HanaAgent 服务器地址/令牌没有（server-info.json 或设置里）。"
    hdr = {"Authorization": "Bearer " + tok}
    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")
    for attempt in (0, 1):
        sess = None if (fresh or attempt == 1) else _load_sess()
        if sess is None:
            sess = _new_session(base, hdr, thinking)
            if sess is None:
                return False, "在 Hana 里建会话失败（/api/sessions/new）。"
            _save_sess(sess)
        t0 = time.time()
        parts: list[str] = []
        try:
            with connect(ws_base + "/ws", additional_headers=hdr, open_timeout=10, max_size=16 * 1024 * 1024) as ws:
                ws.send(json.dumps({"type": "prompt", "text": q, "sessionId": sess["sessionId"], "sessionPath": sess["path"]}, ensure_ascii=False))
                while time.time() - t0 < timeout:
                    try:
                        m = ws.recv(timeout=5)
                    except TimeoutError:
                        continue
                    try:
                        d = json.loads(m)
                    except Exception:  # noqa: BLE001
                        continue
                    ty = d.get("type")
                    if ty == "text_delta":
                        parts.append(str(d.get("delta") or ""))
                    elif ty in ("stream_turn_end", "turn_end"):
                        break
                    elif ty == "error":
                        raise RuntimeError(str(d.get("message") or "error"))
            ans = "".join(parts).strip()
            if ans:
                return True, ans
            if attempt == 0:   # 会话可能过期/被删，换新会话再来一次
                try:
                    SESSION_FILE.unlink()
                except Exception:  # noqa: BLE001
                    pass
                continue
            return False, "Hana 没说出话（没收到 text_delta）。"
        except Exception as exc:  # noqa: BLE001
            if attempt == 0:
                try:
                    SESSION_FILE.unlink()
                except Exception:  # noqa: BLE001
                    pass
                continue
            return False, f"连 Hana 开会话失败：{type(exc).__name__}: {exc}"
    return False, "Hana 问话没成。"


def new_conversation() -> str:
    """丢掉旧会话，下回开一个新的。"""
    try:
        SESSION_FILE.unlink()
    except Exception:  # noqa: BLE001
        pass
    return "下次会开一个新的 Hana 会话。"


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "new":
        print(new_conversation())
    else:
        ok, a = ask(" ".join(sys.argv[1:]) or "用一句话说你在干什么")
        print("OK" if ok else "FAIL", a[:500])
