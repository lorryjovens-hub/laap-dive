# -*- coding: utf-8 -*-
"""DeepSeek 全家桶（api.deepseek.com）——搜索 / 网页抓取 / 视觉 / OCR / 语音。

为什么单独一个模块：
  以前 web_search 是去爬夸克/360 的搜索结果页（快但杂、没有权威排序、没有日期）；
  研究模式下更要命——证据来源差一层。DeepSeek 官方把这些都做成了 API：

    POST /v1/tools/search   {query, count≤50, need_content, ori_question, type}  → results[{title,url,summary,content,date,authority,rerank_score}]
    POST /v1/tools/fetch    {url}                                               → {title, content(markdown)}
    POST /v1/tools/ocr      multipart file                                      → pages[{text}]
    POST /v1/tools/asr      multipart file                                      → {text, duration_ms}
    POST /v1/tools/tts      {text, voice_id, format}                            → wav/pcm
    POST /chat/completions  image_url(data URL) → deepseek-flash 直接读图（视觉）

鉴权同一个 Bearer key（设置里的视觉/主脑 key）。能力开关（capabilities）：
    dssearch  → web_search / web_fetch / 研究取证 是否走官方 API（默认开，挂了自动回落旧路）
    dsmedia   → OCR / ASR / TTS 用官方 API（默认关：本地已有 SenseVoice/本地 TTS，省钱）

本模块只做"调 API 拿结构化结果"，不掺业务；调用方失败时自己回落。
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

BASE = os.environ.get("LAAP_DEEPSEEK_BASE", "https://api.deepseek.com").rstrip("/")
TIMEOUT = 40.0


def key() -> str:
    """DeepSeek key：设置里视觉那份 → 主脑路由 → 环境变量。"""
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        k = ""
        try:
            k = str((S.load().get("vision") or {}).get("api_key") or "")
        except Exception:  # noqa: BLE001
            k = ""
        if not k:
            try:
                k = str(S.effective_vision_key() or "")
            except Exception:  # noqa: BLE001
                k = ""
        if k:
            return k
    except Exception:  # noqa: BLE001
        pass
    try:
        import laap_dive_roles as R  # noqa: PLC0415
        c = R.resolve("brain") or {}
        return str(c.get("api_key") or "")
    except Exception:  # noqa: BLE001
        return str(os.environ.get("DEEPSEEK_API_KEY") or "")


def enabled(cap: str = "dssearch", default: bool = True) -> bool:
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        return bool((S.load().get("capabilities") or {}).get(cap, default))
    except Exception:  # noqa: BLE001
        return default


_S = None


def _sess() -> "requests.Session":
    global _S
    if _S is None:
        s = requests.Session()
        s.trust_env = False     # 本机系统代理是死的（127.0.0.1:17898），一律直连
        _S = s
    return _S


def _headers(extra: Optional[dict] = None) -> Dict[str, str]:
    h = {"Authorization": "Bearer " + key()}
    if extra:
        h.update(extra)
    return h


# ────────────────────────── 搜索 ──────────────────────────

def search(query: str, count: int = 8, need_content: bool = False, ori_question: str = "",
           typ: str = "text", timeout: float = TIMEOUT) -> List[Dict[str, Any]]:
    """官方 Search API。返回结构化结果列表（空 = 没结果，抛异常 = 出错）。"""
    q = str(query or "").strip()
    if not q:
        return []
    k = key()
    if not k:
        raise RuntimeError("没有 DeepSeek key")
    body: Dict[str, Any] = {"query": q[:10000], "count": max(1, min(50, int(count or 8))),
                            "need_content": bool(need_content), "type": typ or "text"}
    if ori_question:
        body["ori_question"] = str(ori_question)[:10000]
    r = _sess().post(BASE + "/v1/tools/search", headers=_headers({"Content-Type": "application/json"}),
                     json=body, timeout=(4, timeout))
    r.raise_for_status()
    d = r.json() or {}
    out: List[Dict[str, Any]] = []
    for it in (d.get("results") or []):
        if not isinstance(it, dict):
            continue
        out.append({
            "title": str(it.get("title") or "")[:200],
            "url": str(it.get("url") or ""),
            "snippet": str(it.get("snippet") or ""),
            "summary": str(it.get("summary") or ""),
            "content": str(it.get("content") or ""),
            "site": str(it.get("site_name") or ""),
            "date": str(it.get("date") or ""),
            "authority": it.get("authority"),
            "score": it.get("rerank_score"),
        })
    return out


def search_text(query: str, count: int = 8, ori_question: str = "", timeout: float = TIMEOUT) -> str:
    """给 web_search 用的文本格式：`1. 标题（日期）｜摘要｜链接`（与旧 scraper 的格式一致，研究模块 _parse_search 能直接吃）。"""
    rows = search(query, count=count, need_content=False, ori_question=ori_question, timeout=timeout)
    lines: List[str] = []
    for i, it in enumerate(rows, 1):
        snip = (it.get("summary") or it.get("snippet") or "").replace("｜", " ").replace("\n", " ").strip()
        date = f"（{it['date'][:10]}）" if it.get("date") else ""
        lines.append(f"{i}. {it['title']}{date}｜{snip[:220]}｜{it['url']}")
    return "\n".join(lines)


# ────────────────────────── 抓取 ──────────────────────────

def fetch(url: str, timeout: float = TIMEOUT) -> Dict[str, str]:
    """官方 Web Fetch：返回 {title, content(markdown)}。"""
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        raise ValueError("只抓 http/https 链接")
    k = key()
    if not k:
        raise RuntimeError("没有 DeepSeek key")
    r = _sess().post(BASE + "/v1/tools/fetch", headers=_headers({"Content-Type": "application/json"}),
                     json={"url": u[:8192]}, timeout=(4, timeout))
    r.raise_for_status()
    d = r.json() or {}
    return {"title": str(d.get("title") or ""), "content": str(d.get("content") or "")}


def fetch_text(url: str, limit: int = 6000, timeout: float = TIMEOUT) -> str:
    d = fetch(url, timeout=timeout)
    t = (d.get("title") or "").strip()
    c = (d.get("content") or "").strip()
    return ((t + "\n\n" + c) if t else c)[:int(limit)].strip()


# ────────────────────────── 多模态（视觉走 chat/completions） ──────────────────────────

def vision(question: str, image_path: str = "", image_bytes: Optional[bytes] = None,
           model: str = "deepseek-flash", timeout: float = 60.0, mime: str = "image/jpeg") -> str:
    """deepseek-flash 直接读图（data URL）。返回文本。"""
    k = key()
    if not k:
        raise RuntimeError("没有 DeepSeek key")
    if image_bytes is None:
        p = Path(str(image_path))
        image_bytes = p.read_bytes()
        mime = mimetypes.guess_type(str(p))[0] or mime
    b64 = base64.b64encode(image_bytes).decode("ascii")
    body = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": str(question or "描述这张图。")[:4000]},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }],
        "max_tokens": 1200,
    }
    r = _sess().post(BASE + "/chat/completions", headers=_headers({"Content-Type": "application/json"}),
                     json=body, timeout=(6, timeout))
    r.raise_for_status()
    d = r.json() or {}
    ch = (d.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    return str(msg.get("content") or "").strip()


# ────────────────────────── OCR / ASR / TTS ──────────────────────────

def ocr(path: str, timeout: float = 90.0) -> str:
    """官方 OCR：返回所有页文字拼起来。"""
    k = key()
    if not k:
        raise RuntimeError("没有 DeepSeek key")
    p = Path(str(path))
    with open(p, "rb") as f:
        r = _sess().post(BASE + "/v1/tools/ocr", headers=_headers(),
                         files={"file": (p.name, f, mimetypes.guess_type(str(p))[0] or "application/octet-stream")},
                         timeout=(6, timeout))
    r.raise_for_status()
    d = r.json() or {}
    parts = [str(pg.get("text") or "") for pg in (d.get("pages") or []) if isinstance(pg, dict)]
    return "\n".join(x for x in parts if x).strip()


def asr(path: str, timeout: float = 90.0) -> str:
    """官方 ASR：返回转写文本。"""
    k = key()
    if not k:
        raise RuntimeError("没有 DeepSeek key")
    p = Path(str(path))
    with open(p, "rb") as f:
        r = _sess().post(BASE + "/v1/tools/asr", headers=_headers(),
                         files={"file": (p.name, f, mimetypes.guess_type(str(p))[0] or "application/octet-stream")},
                         timeout=(6, timeout))
    r.raise_for_status()
    return str((r.json() or {}).get("text") or "").strip()


def tts(text: str, voice: str = "stella", fmt: str = "wav", timeout: float = 60.0) -> bytes:
    """官方 TTS：默认返回 wav 字节；fmt='pcm' 是 24k s16le 裸流。"""
    k = key()
    if not k:
        raise RuntimeError("没有 DeepSeek key")
    body: Dict[str, Any] = {"text": str(text or "")[:4000], "voice_id": voice}
    if fmt and fmt != "wav":
        body["format"] = fmt
    r = _sess().post(BASE + "/v1/tools/tts", headers=_headers({"Content-Type": "application/json"}),
                     json=body, timeout=(6, timeout))
    r.raise_for_status()
    return r.content


def health() -> Dict[str, Any]:
    """给控制口 /status 用：有没有 key、开没开 dssearch/dsmedia。"""
    return {"has_key": bool(key()), "dssearch": enabled("dssearch", True), "dsmedia": enabled("dsmedia", False)}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "search":
        print(search_text(" ".join(sys.argv[2:]) or "DeepSeek V4"))
    elif len(sys.argv) > 1 and sys.argv[1] == "fetch":
        print(fetch_text(sys.argv[2])[:800])
    else:
        print(json.dumps(health(), ensure_ascii=False))
