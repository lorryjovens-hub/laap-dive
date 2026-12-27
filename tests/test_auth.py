# -*- coding: utf-8 -*-
"""本地鉴权回归：控制口 8815 要令牌、Origin 白名单。

跑法：python tests/test_auth.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

_tmp = tempfile.mkdtemp(prefix="dive-auth-test-")
os.environ["LAAP_DIVE_STATE_DIR"] = _tmp
os.environ["LAAP_DIVE_SETTINGS"] = str(Path(_tmp) / "dive-settings.json")
os.environ.pop("LAAP_DIVE_NO_AUTH", None)


def _req(url: str, headers: dict | None = None, method: str = "GET", data: bytes | None = None):
    r = urllib.request.Request(url, headers=headers or {}, method=method, data=data)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main() -> int:
    import laap_dive_auth as A

    # 1) 令牌：首次生成、稳定、比较是常数时间且错误值不过
    t = A.ensure_token()
    assert len(t) >= 24, t
    assert A.ensure_token() == t
    assert A.token_ok(t) and not A.token_ok(t + "x") and not A.token_ok("")
    assert Path(A.TOKEN_FILE).exists()

    # 2) Origin 白名单
    assert A.origin_ok(None) and A.origin_ok("")
    assert A.origin_ok("http://127.0.0.1:8812")
    assert A.origin_ok("http://localhost:8812")
    assert not A.origin_ok("https://evil.example")
    assert not A.origin_ok("http://127.0.0.1:9999")

    # 3) 控制口：起在随机端口上
    import laap_dive_control as C

    C.start(port=0)
    port = C._SRV.server_address[1]
    base = f"http://127.0.0.1:{port}"

    # 没令牌 → 401
    code, body = _req(base + "/config")
    assert code == 401, (code, body[:120])
    # 错令牌 → 401
    code, _ = _req(base + "/config", {"X-Dive-Token": "nope"})
    assert code == 401
    # 正确 header → 200
    code, body = _req(base + "/config", {"X-Dive-Token": t})
    assert code == 200 and json.loads(body).get("ok") is True
    # 查询串令牌（<img src> 这类带不了头）→ 200
    code, _ = _req(base + "/config?token=" + t)
    assert code == 200
    # 陌生 Origin → 401（就算带了令牌）
    code, _ = _req(base + "/config", {"X-Dive-Token": t, "Origin": "https://evil.example"})
    assert code == 401, code
    # 我们自己的页面 Origin → 200 + 回显该 Origin，且不是 *
    req = urllib.request.Request(base + "/config", headers={"X-Dive-Token": t, "Origin": "http://127.0.0.1:8812"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        assert resp.headers.get("Access-Control-Allow-Origin") == "http://127.0.0.1:8812"
    # 陌生 Origin 的 OPTIONS 预检 → 403
    code, _ = _req(base + "/config", {"Origin": "https://evil.example"}, method="OPTIONS")
    assert code == 403, code
    # 不带 Origin 的 OPTIONS（本机脚本）→ 200
    code, _ = _req(base + "/config", method="OPTIONS")
    assert code == 200
    # POST 也要令牌
    code, _ = _req(base + "/config", {"Content-Type": "application/json"}, "POST", b"{}")
    assert code == 401, code

    # 4) 网关 WS 门（同一个 token_ok）→ 用一个假的 request 对象打 _health_response
    import laap_dive_gateway as GW
    from websockets.datastructures import Headers

    class _Req:
        def __init__(self, path: str, headers: dict | None = None):
            self.path = path
            self.headers = Headers(headers or {})

    assert GW._health_response(None, _Req("/ping")) is not None  # /ping 永远开（launcher 用）
    r0 = GW._health_response(None, _Req("/"))
    assert r0 is not None and r0.status_code == 401, r0
    r1 = GW._health_response(None, _Req("/?token=" + t))
    assert r1 is None, "带对令牌的 WS 升级应该放过（返回 None 表示不拦截）"
    r2 = GW._health_response(None, _Req("/?token=bad"))
    assert r2 is not None and r2.status_code == 401

    C.stop()
    print("PASS laap-dive 本地鉴权（令牌生成/校验、Origin 白名单、控制口 401/200、网关 WS 门）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
