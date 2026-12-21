# -*- coding: utf-8 -*-
"""LAAP-dive 的画笔：生图 / 生视频。

生图：Pollinations（免 key、5 秒左右）→ 存 `_state/dive-generated/`。
      返回值里带 `[[img:<path>]]` 标记，网关看到就顺手推给界面显示。
生视频：先问 HanaAgent 的媒体服务有没有能用的视频 provider（/api/media/video/providers）；
      有就走它（submit + 轮询任务），没有就**直说没有**——不假装、不拿静态图糊人。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Optional

import requests

import laap_dive_settings as S

HERE = Path(__file__).resolve().parent
GEN_DIR = Path(os.environ.get("LAAP_DIVE_GEN_DIR") or (HERE / "_state" / "dive-generated"))

_RATIO = {"1:1": (1024, 1024), "16:9": (1280, 720), "9:16": (720, 1280), "4:3": (1152, 864),
          "3:4": (864, 1152), "3:2": (1200, 800), "2:3": (800, 1200), "21:9": (1344, 576)}


def _save_ext(data: bytes, ts: str, ext: str = "jpg") -> Path:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    p = GEN_DIR / f"img-{ts}.{ext}"
    p.write_bytes(data)
    return p


def _pollinations(prompt: str, ratio: str) -> tuple[Optional[bytes], str]:
    w, h = _RATIO.get(ratio, (1024, 1024))
    url = "https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt, safe="")
    q = {"width": w, "height": h, "nologo": "true", "seed": int(time.time()) % 1000000}
    try:
        r = requests.get(url, params=q, timeout=90, headers={"User-Agent": "Mozilla/5.0 LAAP-dive"})
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
            return r.content, ""
        return None, f"HTTP {r.status_code}"
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def generate_image(prompt: str, ratio: str = "1:1") -> str:
    p = str(prompt or "").strip()
    if not p:
        return "要画什么？说一句画面内容。"
    if not S.enabled("image"):
        return "生图被关了（右键设置里打开）。"
    data, err = _pollinations(p, ratio if ratio in _RATIO else "1:1")
    if data is None:
        return f"生图没成（{err}）。"
    path = _save_ext(data, time.strftime("%m%d-%H%M%S"))
    return f"图生成好了：{p}（{path}）[[img:{path}]]"


def _hana(sess: Optional[dict] = None):
    base, tok = S.effective_hana()
    return base, {"Authorization": "Bearer " + tok} if tok else {}


def video_providers() -> list[dict]:
    """问 HanaAgent：现在有哪些视频 provider、有没有凭据。"""
    base, h = _hana()
    if not base or "Authorization" not in h:
        return []
    try:
        r = requests.get(base + "/api/media/video/providers", headers=h, timeout=8)
        prov = (r.json() or {}).get("providers") or {}
        out = []
        for k, v in prov.items():
            out.append({"id": k, "name": v.get("displayName") or k, "has_credentials": bool(v.get("hasCredentials")),
                        "models": [m.get("id") for m in (v.get("models") or [])][:3]})
        return out
    except Exception:  # noqa: BLE001
        return []


def generate_video(prompt: str, seconds: int = 5) -> str:
    p = str(prompt or "").strip()
    if not p:
        return "要什么视频？说一句画面。"
    if not S.enabled("video"):
        return "生视频被关了（右键设置里打开）。"
    provs = video_providers()
    usable = [x for x in provs if x["has_credentials"] and x["models"]]
    if not usable:
        names = "、".join(f"{x['name']}（无凭据）" for x in provs) or "（一个都没登记）"
        return ("现在没有能用的视频生成服务：Hana 那边登记的 " + names +
                "。去设置里配一个视频模型的 key 我就能接上——这会儿直说没成，不拿静态图糊弄。")
    # 有可用 provider 时：交给 Hana 的媒体接口（异步任务，轮询）
    base, h = _hana()
    try:
        info = {}
        try:
            info = json.loads((S.LAAP / "server-info.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
        r = requests.post(base + "/api/media/video/generate",
                          headers={**h, "Content-Type": "application/json"},
                          json={"prompt": p, "duration": seconds, "provider": usable[0]["id"]}, timeout=30)
        d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text[:200]}
        task = d.get("taskId") or d.get("id") or (d.get("task") or {}).get("id")
        if not task:
            return f"视频任务没建起来：{str(d)[:200]}"
        deadline = time.time() + 300
        while time.time() < deadline:
            time.sleep(4)
            try:
                t = requests.get(base + f"/api/media/tasks/{task}", headers=h, timeout=10).json()
            except Exception:  # noqa: BLE001
                continue
            st = (t.get("status") or (t.get("task") or {}).get("status") or "").lower()
            if st in ("done", "succeeded", "completed", "failed", "error"):
                path = t.get("path") or t.get("filePath") or (t.get("task") or {}).get("path") or ""
                if st == "failed" or st == "error":
                    return f"视频生成失败：{str(t)[:200]}"
                return f"视频生成好了：{p}（{path}）[[video:{path}]]"
        return "视频任务跑了 5 分钟还没好，到 Hana 的媒体任务里看。"
    except Exception as exc:  # noqa: BLE001
        return f"调视频服务出错：{type(exc).__name__}: {exc}"
