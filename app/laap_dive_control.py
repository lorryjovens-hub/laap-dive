# -*- coding: utf-8 -*-
"""LAAP-dive 的控制口（http://127.0.0.1:8815，只绑回环）。

网关自己只管语音流；设置面板、小智硬件、别的智能体要读写设置/调工具走这个口：
  GET  /config    → 设置（密钥只回 has_key）
  POST /config    → 深合并保存（面板的“应用”按钮）
  GET  /status    → 网关活着没、能力开关概览
  POST /tool      → {"name":"see_screen","args":{...}} 跑一个 dive 工具（给小智桥用）
  GET  /media?path=... → 把 _state/dive-generated 下生成的图给界面看
"""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

import laap_dive_settings as S
import laap_dive_auth as AUTH

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
GEN_DIR = Path(os.environ.get("LAAP_DIVE_GEN_DIR") or (STATE / "dive-generated"))
SHOT_DIR = Path(os.environ.get("LAAP_DIVE_SHOT_DIR") or (STATE / "dive-shots"))
RESEARCH_DIR = Path(os.environ.get("LAAP_DIVE_RESEARCH_DIR") or (STATE / "dive-research"))
HOST, PORT = "127.0.0.1", int(os.environ.get("LAAP_DIVE_CONTROL_PORT", "8815"))

_ALLOW_MEDIA_DIRS = [GEN_DIR.resolve(), SHOT_DIR.resolve(), RESEARCH_DIR.resolve()]

# POST /config 存完之后的回调（网关注册：踢一下在线会话，让新设置立刻生效）
_ON_SAVE: Optional[Callable[[dict], None]] = None


def set_on_save(fn: Optional[Callable[[dict], None]]) -> None:
    """注册「设置刚保存」的回调（网关在启动时挂上）。"""
    global _ON_SAVE
    _ON_SAVE = fn


class _Handler(BaseHTTPRequestHandler):
    server_version = "LAAPDiveControl/1.0"
    status_fn: Optional[Callable[[], dict]] = None

    def log_message(self, fmt, *args):  # noqa: D401
        return  # 安静

    # ── helpers ──
    def _origin(self) -> str:
        """允许的页面来源回显（不再是 *）：陌生 Origin 不回 ACAO，浏览器就看不到响应。"""
        o = (self.headers.get("Origin") or "").strip()
        return o if o and AUTH.origin_ok(o) else ""

    def _auth_ok(self) -> bool:
        """令牌：X-Dive-Token 头，或 ?token= 查询串（<img src> 这类带不了头）；Origin 必须在白名单。"""
        if not AUTH.origin_ok(self.headers.get("Origin")):
            return False
        tok = self.headers.get("X-Dive-Token") or ""
        if not tok:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            tok = (q.get("token") or [""])[0]
        return AUTH.token_ok(tok)

    def _send(self, code: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        o = self._origin()
        if o:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-dive-token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            d = json.loads(raw.decode("utf-8")) if raw else {}
            return d if isinstance(d, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    # ── verbs ──
    def do_OPTIONS(self):  # noqa: N802
        o = (self.headers.get("Origin") or "").strip()
        if o and not AUTH.origin_ok(o):
            return self._send(403, {"ok": False, "error": "origin not allowed"})
        self._send(200, {"ok": True})

    def do_GET(self):  # noqa: N802
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized：需要 X-Dive-Token（见 dive-token.txt）"})
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/config", "/api/config"):
            return self._send(200, {"ok": True, **S.public_view()})
        if u.path in ("/status", "/health", "/api/status"):
            st = {"ok": True, "service": "laap-dive-control", "ts": time.time()}
            try:
                if self.status_fn:
                    st.update(self.status_fn() or {})
            except Exception as exc:  # noqa: BLE001
                st["status_error"] = f"{type(exc).__name__}: {exc}"
            return self._send(200, st)
        if u.path == "/media":
            q = urllib.parse.parse_qs(u.query)
            p = (q.get("path") or [""])[0]
            return self._serve_media(p)
        if u.path in ("/history/month", "/api/history/month"):
            q = urllib.parse.parse_qs(u.query)
            try:
                import laap_dive_history as H  # noqa: PLC0415
                y = int((q.get("y") or [time.strftime("%Y")])[0])
                m = int((q.get("m") or [time.strftime("%m")])[0])
                return self._send(200, {"ok": True, **H.month(y, m)})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/history/day", "/api/history/day"):
            q = urllib.parse.parse_qs(u.query)
            d = (q.get("d") or [time.strftime("%Y-%m-%d")])[0]
            try:
                import laap_dive_history as H  # noqa: PLC0415
                return self._send(200, {"ok": True, **H.day(d)})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/history/stats", "/api/history/stats"):
            try:
                import laap_dive_history as H  # noqa: PLC0415
                return self._send(200, {"ok": True, **H.stats()})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/drive", "/api/drive"):
            # 内驱场（PSI-RSI 状态 → 这一轮的行为参数 + 渲染出来的 instructions）
            try:
                import laap_dive_drive as D  # noqa: PLC0415
                snap = D.snapshot()
                fld = D.field(snap)
                ins = D.instruction()
                pl = {}
                try:
                    import laap_dive_plan as PL  # noqa: PLC0415
                    pl = PL.plan()
                    ins = ins + chr(10) + PL.render(pl)
                except Exception:  # noqa: BLE001
                    pass
                return self._send(200, {"ok": True, "field": fld, "drives": snap.get("drives"),
                                        "emotion": snap.get("emotion"), "bond": snap.get("bond"),
                                        "growth": snap.get("growth"), "plan": pl, "instruction": ins})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/models", "/api/models"):
            # 设置页模型下拉：GET /models?role=vision|brain|code[&refresh=1]（用该 role 当前 base+key 去问 /models）
            q = urllib.parse.parse_qs(u.query)
            role = str((q.get("role") or ["vision"])[0])[:20]
            refresh = str((q.get("refresh") or ["0"])[0]).lower() in ("1", "true", "yes")
            try:
                import laap_dive_models as M  # noqa: PLC0415
                return self._send(200, M.models_for(role, refresh=refresh))
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/research", "/api/research"):
            # 研究模式状态：GET /research?id=r-xxxxxxxx（不给 id 就列最近的）
            q = urllib.parse.parse_qs(u.query)
            try:
                import laap_dive_research as RS  # noqa: PLC0415
                tid = (q.get("id") or [""])[0]
                if tid:
                    return self._send(200, RS.status(tid))
                return self._send(200, {"ok": True, "items": RS.list_recent(12)})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/stage", "/api/stage"):
            try:
                import laap_dive_stage as STG  # noqa: PLC0415
                return self._send(200, STG.status())
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/hot", "/api/hot"):
            try:
                import laap_dive_hot as HOT  # noqa: PLC0415
                return self._send(200, {"ok": True, **HOT.status()})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/db", "/api/db"):
            try:
                import laap_dive_chatlog as CL  # noqa: PLC0415
                return self._send(200, {"ok": True, **CL.stats()})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/proactive", "/api/proactive"):
            try:
                import laap_dive_proactive as P  # noqa: PLC0415
                return self._send(200, {"ok": True, **P.status()})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/screen/tokens", "/api/screen/tokens"):
            q = urllib.parse.parse_qs(u.query)
            deep = str((q.get("deep") or ["0"])[0]).lower() in ("1", "true", "yes")
            try:
                import laap_dive_screentok as ST  # noqa: PLC0415
                return self._send(200, {"ok": True, **ST.compile_tokens(deep=deep)})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized：需要 X-Dive-Token（见 dive-token.txt）"})
        u = urllib.parse.urlparse(self.path)
        body = self._body()
        if u.path in ("/config", "/api/config"):
            patch = body.get("patch") if isinstance(body.get("patch"), dict) else body
            patch.pop("ok", None)
            try:
                S.save(patch)
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            # 存完立刻生效：让网关把在线语音会话踢一下（页面会自动重连，新的 session.create 就带新配置）
            try:
                if _ON_SAVE is not None:
                    _ON_SAVE(patch)
            except Exception:  # noqa: BLE001
                pass
            return self._send(200, {"ok": True, **S.public_view()})
        if u.path in ("/tool", "/api/tool"):
            name = str(body.get("name") or "")
            args = body.get("args") if isinstance(body.get("args"), dict) else {}
            try:
                import laap_dive_tools as DT  # noqa: PLC0415

                text = DT.run_tool(name, args)
                return self._send(200, {"ok": True, "text": str(text)})
            except Exception as exc:  # noqa: BLE001
                return self._send(200, {"ok": False, "text": f"工具出错：{type(exc).__name__}: {exc}"})
        if u.path in ("/say", "/api/say"):
            # 打字 → 文字脑（同一个人，带工具）。跑在线程池里：一轮可能十几秒，别堵住控制口。
            text = str(body.get("text") or "").strip()
            if not text:
                return self._send(400, {"ok": False, "error": "text 为空"})
            import concurrent.futures as _cf  # noqa: PLC0415
            try:
                import laap_dive_textbrain as TB  # noqa: PLC0415
                hist = body.get("history") if isinstance(body.get("history"), list) else None
                want_clip = bool(body.get("clip"))
                if not want_clip:
                    try:
                        want_clip = bool((S.load().get("research") or {}).get("voice_clip"))
                    except Exception:  # noqa: BLE001
                        want_clip = False
                with _cf.ThreadPoolExecutor(max_workers=1) as ex:
                    res = ex.submit(TB.ask, text, hist, True, want_clip).result(timeout=180)
                return self._send(200, res)
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}", "reply": ""})
        if u.path in ("/screen/annotate", "/api/screen/annotate"):
            deep = bool(body.get("deep"))
            try:
                import laap_dive_screentok as ST  # noqa: PLC0415
                p = ST.annotate(deep=deep)
                ok = str(p).lower().endswith((".png", ".jpg", ".jpeg"))
                return self._send(200, {"ok": ok, "path": p if ok else "", "text": p})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/open", "/api/open"):
            # 设置页里的「去申请」按钮：用系统浏览器打开申请页
            url = str(body.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                return self._send(400, {"ok": False, "error": "只开 http/https 链接"})
            try:
                os.startfile(url)  # noqa: S606
                return self._send(200, {"ok": True, "url": url})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/proactive/config", "/api/proactive/config"):
            try:
                import laap_dive_proactive as P  # noqa: PLC0415
                patch = body.get("patch") if isinstance(body.get("patch"), dict) else body
                patch = {k: v for k, v in patch.items() if k in P.DEFAULTS}
                S.save({"proactive": patch})
                return self._send(200, {"ok": True, **P.cfg()})
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/research", "/api/research"):
            # 开一篇研究（后台跑；进度用 GET /research?id= 轮询，成稿会从 WS 推 research_done）
            qtext = str(body.get("q") or body.get("question") or "").strip()
            if not qtext:
                return self._send(400, {"ok": False, "error": "q 为空"})
            depth = str(body.get("depth") or "")
            if not depth:
                try:
                    depth = str((S.load().get("research") or {}).get("depth") or "standard")
                except Exception:  # noqa: BLE001
                    depth = "standard"
            try:
                import laap_dive_research as RS  # noqa: PLC0415
                r = RS.start(qtext, depth, str(body.get("model") or ""))
                return self._send(200 if r.get("ok") else 400, r)
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/stage", "/api/stage"):
            # 无边框上屏：{"path": "..."} → 屏幕上放出来（自动认图片/视频/录音）
            try:
                import laap_dive_stage as STG  # noqa: PLC0415
                r = STG.show(str(body.get("path") or ""), str(body.get("kind") or ""),
                             str(body.get("title") or ""), int(body.get("size") or 0))
                return self._send(200 if r.get("ok") else 400, r)
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/stage/hide", "/api/stage/hide"):
            try:
                import laap_dive_stage as STG  # noqa: PLC0415
                return self._send(200, STG.hide())
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/reload", "/api/reload"):
            # 手动热重载：重载可热加载模块 + 推 reload 让页面刷新（改主文件时网关自己会退出重启）
            try:
                import laap_dive_hot as HOT  # noqa: PLC0415
                return self._send(200, HOT.reload_now())
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if u.path in ("/media/upload", "/api/media/upload"):
            # 用户往对话框里丢的文件（图/录音/视频）：base64 → 存到 GEN_DIR/uploads/，回路径给前端显示
            try:
                import base64  # noqa: PLC0415
                raw = str(body.get("b64") or "")
                name = str(body.get("name") or "upload.bin")[:80]
                ext = Path(name).suffix.lower()[:8] or ".bin"
                if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".wav", ".mp3", ".m4a", ".ogg"):
                    return self._send(400, {"ok": False, "error": "不支持的格式"})
                data = base64.b64decode(raw.split(",")[-1])
                if not data or len(data) > 60 * 1024 * 1024:
                    return self._send(400, {"ok": False, "error": "空文件或太大（>60MB）"})
                updir = GEN_DIR / "uploads"
                updir.mkdir(parents=True, exist_ok=True)
                stem = "".join(ch for ch in Path(name).stem if ch.isalnum())[:16] or "clip"
                p = updir / ("up-" + time.strftime("%m%d-%H%M%S") + "-" + stem + ext)
                p.write_bytes(data)
                kind = ("image" if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif")
                        else ("video" if ext in (".mp4", ".webm") else "audio"))
                out = {"ok": True, "path": str(p), "kind": kind, "name": name}
                if kind == "audio":
                    # 录音 → 转写（本地 SenseVoice 先试；不行再 DeepSeek ASR；都不行就把原文留着）
                    txt = ""
                    try:
                        import laap_dive_localvoice as LV  # noqa: PLC0415
                        if ext == ".wav":
                            txt = LV.asr_wav(data, "zh") or ""
                    except Exception:  # noqa: BLE001
                        pass
                    if not txt:
                        try:
                            import laap_dive_ds as _DS  # noqa: PLC0415
                            txt = _DS.asr(str(p)) or ""
                        except Exception:  # noqa: BLE001
                            pass
                    out["text"] = txt[:4000]
                elif kind == "video":
                    # 视频 → 抽 3 帧拼成一张预览图（给 see_image 看）+ 时长
                    try:
                        import cv2  # noqa: PLC0415
                        cap = cv2.VideoCapture(str(p))
                        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
                        n = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                        dur = (n / fps) if fps else 0.0
                        frames = []
                        for frac in (0.08, 0.5, 0.85):
                            if n <= 0:
                                break
                            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * frac))
                            ok, fr = cap.read()
                            if not ok:
                                continue
                            h, w = fr.shape[:2]
                            sc = 520.0 / max(w, h)
                            fr = cv2.resize(fr, (int(w * sc), int(h * sc)))
                            fp = updir / (p.stem + f"-f{len(frames) + 1}.jpg")
                            cv2.imwrite(str(fp), fr, [cv2.IMWRITE_JPEG_QUALITY, 82])
                            frames.append(str(fp))
                        cap.release()
                        sheet = ""
                        if frames:
                            from PIL import Image  # noqa: PLC0415
                            ims = [Image.open(f) for f in frames]
                            W = sum(i.width for i in ims)
                            H = max(i.height for i in ims)
                            sh = Image.new("RGB", (W, H), (10, 12, 18))
                            x = 0
                            for im in ims:
                                sh.paste(im, (x, 0))
                                x += im.width
                            sp = updir / (p.stem + "-sheet.jpg")
                            sh.save(str(sp), quality=85)
                            sheet = str(sp)
                        out["frames"] = frames
                        out["preview"] = sheet
                        out["duration_s"] = round(dur, 1)
                    except Exception as exc:  # noqa: BLE001
                        out["video_error"] = f"{type(exc).__name__}: {exc}"[:160]
                elif kind == "image":
                    # 图太小时也给个尺寸信息，方便模型知道分辨率
                    try:
                        from PIL import Image as _Im  # noqa: PLC0415
                        with _Im.open(str(p)) as im:
                            out["size"] = [im.width, im.height]
                    except Exception:  # noqa: BLE001
                        pass
                return self._send(200, out)
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        self._send(404, {"ok": False, "error": "not found"})

    def _serve_media(self, path: str) -> None:
        try:
            p = Path(path).resolve()
        except Exception:  # noqa: BLE001
            return self._send(400, {"ok": False})
        if not any(str(p).lower().startswith(str(d).lower() + os.sep) for d in _ALLOW_MEDIA_DIRS) or not p.exists():
            return self._send(403, {"ok": False, "error": "forbidden"})
        data = p.read_bytes()
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        o = self._origin()
        if o:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(data)


_SRV: Optional[ThreadingHTTPServer] = None
_THREAD: Optional[threading.Thread] = None


def start(status_fn: Optional[Callable[[], dict]] = None, port: int = PORT) -> str:
    """后台线程起控制口（幂等）。"""
    global _SRV, _THREAD
    if _SRV is not None:
        return f"http://{HOST}:{port}"
    _Handler.status_fn = staticmethod(status_fn) if status_fn else None
    srv = ThreadingHTTPServer((HOST, port), _Handler)
    srv.daemon_threads = True
    _SRV = srv
    _THREAD = threading.Thread(target=srv.serve_forever, name="dive-control", daemon=True)
    _THREAD.start()
    return f"http://{HOST}:{port}"


def stop() -> None:
    global _SRV
    if _SRV is not None:
        try:
            _SRV.shutdown()
        except Exception:  # noqa: BLE001
            pass
        _SRV = None


if __name__ == "__main__":
    print(start(lambda: {"pid": os.getpid()}))
    while True:
        time.sleep(3600)
