# -*- coding: utf-8 -*-
"""本地鉴权 —— 控制口 8815 / 网关门 8814 的访问令牌。

为什么需要：
  两个口都只绑 127.0.0.1，所以公网进不来。但**你自己浏览器里开着的任意网页**也能对
  http://127.0.0.1:8815 发请求（之前还回 Access-Control-Allow-Origin: *）。
  没有令牌就等于：任何网页都能改配置、替你说话、调工具。

做法：
  · 首次用到时生成 32 字节随机令牌，写 <STATE>/dive-token.txt（当前用户可读）
  · 前端由悬浮球窗口打开时 URL 上带 ?token=…；之后每个请求带 X-Dive-Token 头（或 ?token= 查询串）
  · WebSocket 连接带 ?token=…
  · Origin 头在的时候，必须是我们自己的页面（8812 静态页 / 8815 控制口 / 5173 开发服）

不开鉴权逃生门（仅排障用）：LAAP_DIVE_NO_AUTH=1
"""
from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE.parent / "_state"))
TOKEN_FILE = STATE / "dive-token.txt"

# 允许的页面来源（浏览器发跨端口请求时带的 Origin）
_ALLOWED_ORIGINS = {
    "http://127.0.0.1:8812", "http://localhost:8812",     # 静态页（悬浮球窗口 / 浏览器手开）
    "http://127.0.0.1:8815", "http://localhost:8815",     # 控制口自己
    "http://127.0.0.1:5173", "http://localhost:5173",     # vite dev
    "http://127.0.0.1:8814", "http://localhost:8814",
}

_CACHE: dict = {"token": None}
_LOCK = None


def _lock():
    global _LOCK
    if _LOCK is None:
        import threading  # noqa: PLC0415
        _LOCK = threading.Lock()
    return _LOCK


def no_auth() -> bool:
    return os.environ.get("LAAP_DIVE_NO_AUTH") == "1"


def token_path() -> Path:
    return TOKEN_FILE


def ensure_token() -> str:
    """读令牌；没有就生成一个（原子写）。"""
    with _lock():
        if _CACHE["token"]:
            return _CACHE["token"]
        try:
            t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        except Exception:  # noqa: BLE001
            t = ""
        if len(t) < 24:
            t = secrets.token_urlsafe(24)
            try:
                TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = TOKEN_FILE.with_suffix(".tmp")
                tmp.write_text(t, encoding="utf-8")
                os.replace(tmp, TOKEN_FILE)
                try:
                    os.chmod(TOKEN_FILE, 0o600)
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        _CACHE["token"] = t
        return t


def current() -> str:
    return ensure_token()


def token_ok(supplied: Optional[str]) -> bool:
    """常数时间比较。没有任何令牌 → 不通过。"""
    if no_auth():
        return True
    s = str(supplied or "").strip()
    if not s:
        return False
    try:
        return hmac.compare_digest(s, ensure_token())
    except Exception:  # noqa: BLE001
        return False


def origin_ok(origin: Optional[str]) -> bool:
    """Origin 头：空（curl / 本机脚本）→ 放行，靠令牌；有值就必须在本机白名单里。"""
    if no_auth():
        return True
    o = str(origin or "").strip().lower()
    if not o:
        return True
    return o in _ALLOWED_ORIGINS


def request_ok(origin: Optional[str], token: Optional[str]) -> bool:
    return origin_ok(origin) and token_ok(token)
