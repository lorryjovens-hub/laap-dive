# -*- coding: utf-8 -*-
"""热加载 / 热更新：改完代码不用手动重启（网关进程 2 秒内自动吃上新代码）。

两条路：
  ① 前端资源（web/dist 里的 html/js/css）变了 → WS 推 {"type":"reload"} → 页面自己刷新；
  ② 后端 app/*.py 变了：
       · 改的是「无状态小模块」（研究/工具/视觉/生成/角色/计划/事件/舞台 …）→ importlib.reload，原地热加载；
       · 改的是「主文件」（gateway / control / settings / chatlog …）→ 没法安全 reload：
         由 launcher 起着的（env LAAP_DIVE_PYTHON 在）就自己退出，launcher 的守望循环 2 秒内重新拉起
         （顺便推一条 reload 让页面换新资源）；不在 launcher 下就只记日志、等手动重启。

开关：settings["hot"]["enabled"]（默认 true）；环境 LAAP_DIVE_HOT=0 彻底关。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent            # app/
ROOT = HERE.parent
WEB_DIST = ROOT / "web" / "dist"
if not WEB_DIST.exists():
    WEB_DIST = ROOT / "web"          # 安装版：dist 已摊平进 web/（没有 web/dist 这一层）

# 可以安全 importlib.reload 的模块（无状态 / 状态可从外部重建）
RELOADABLE = {
    "laap_dive_research", "laap_dive_tools", "laap_dive_ds", "laap_dive_stage",
    "laap_dive_gen", "laap_dive_vision", "laap_dive_roles", "laap_dive_plan",
    "laap_dive_events", "laap_dive_actions", "laap_dive_recipes", "laap_dive_models",
    "laap_dive_skills", "laap_dive_usertools", "laap_dive_screentok", "laap_dive_proactive",
    "laap_dive_prefs", "laap_dive_drive",
}
# 主文件：改了要整进程重启
MAIN_FILES = {"laap_dive_gateway.py", "laap_dive_control.py", "laap_dive_settings.py",
              "laap_dive_chatlog.py", "laap_dive_textbrain.py", "laap_dive_brain.py",
              "laap_dive_worker.py", "laap_dive_hot.py", "laap_dive_laap.py"}

_STATE: Dict[str, Any] = {"thread": None, "base": None, "pending": None, "log": []}
_LOCK = threading.Lock()


def _log(msg: str) -> None:
    _STATE["log"].append((round(time.time(), 1), msg))
    _STATE["log"] = _STATE["log"][-40:]
    try:
        print("[hot]", msg, flush=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        p = HERE / "_state" / "hot.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def _enabled() -> bool:
    if os.environ.get("LAAP_DIVE_HOT") == "0":
        return False
    try:
        import laap_dive_settings as S  # noqa: PLC0415
        v = (S.load().get("hot") or {}).get("enabled", True)
        return bool(v)
    except Exception:  # noqa: BLE001
        return True


def _snap() -> Dict[str, float]:
    out: Dict[str, float] = {}
    for p in HERE.glob("*.py"):
        try:
            out[str(p.name)] = p.stat().st_mtime
        except OSError:
            pass
    try:
        for p in WEB_DIST.rglob("*"):
            if p.suffix.lower() in (".html", ".js", ".css"):
                try:
                    out["web/" + str(p.relative_to(WEB_DIST)).replace("\\", "/")] = p.stat().st_mtime
                except OSError:
                    pass
    except Exception:  # noqa: BLE001
        pass
    return out


def _push(obj: dict) -> None:
    try:
        import laap_dive_events as EV  # noqa: PLC0415
        EV.push(obj)
    except Exception:  # noqa: BLE001
        pass


def _reload_modules(names: List[str]) -> List[str]:
    """importlib.reload 白名单模块。注意：reload 会重绑模块级变量，已经 import 过的引用仍看旧对象 → 所以
    这里 reload 完再把顶层引用换掉的做法对 Python 无效；能起作用的是「模块里函数读的是模块全局」的那些
    （research / tools 的调用都走 `import xx as X` 再 X.fn，reload 后 X 还是旧 dict → 其实也看不到）。
    诚实地说：importlib.reload 对「from-import 绑死的函数」无效；对「import 模块对象」有效（同一 dict）。
    本项目的调用方多为 `import laap_dive_tools as DT`，reload 后 dict 被原地更新 → 生效。"""
    import importlib
    ok: List[str] = []
    for n in names:
        try:
            mod = __import__(n)
            importlib.reload(mod)
            ok.append(n)
        except Exception as exc:  # noqa: BLE001
            _log(f"reload {n} 失败：{type(exc).__name__}: {exc}")
    return ok


def _restart_self() -> None:
    """推 reload 让页面刷新，然后自己退出（launcher 守望会拉起新进程）。"""
    _push({"type": "reload", "why": "hot"})
    time.sleep(0.3)
    _log("主文件变了 → 退出自己，等 launcher 拉起新进程")
    try:
        import sys as _sys  # noqa: PLC0415
        _sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass
    os._exit(0)


def _loop() -> None:
    base = _snap()
    _STATE["base"] = base
    while True:
        time.sleep(1.5)
        try:
            if not _enabled():
                continue
            cur = _snap()
            changed = [k for k, v in cur.items() if base.get(k) != v]
            if not changed:
                continue
            # 防抖：连续两次快照一致（文件写完、编辑器保存完成）才处理
            time.sleep(1.2)
            cur2 = _snap()
            changed2 = [k for k, v in cur2.items() if base.get(k) != v]
            if not changed2:
                base = cur2
                continue
            py = [c for c in changed2 if c.endswith(".py") and not c.startswith("web/")]
            web = [c for c in changed2 if c.startswith("web/")]
            base = cur2
            if py:
                mains = [c for c in py if c in MAIN_FILES]
                rel = [c[:-3] for c in py if c not in MAIN_FILES and c[:-3] in RELOADABLE]
                other = [c[:-3] for c in py if c not in MAIN_FILES and c[:-3] not in RELOADABLE]
                if mains:
                    if os.environ.get("LAAP_DIVE_PYTHON"):
                        _restart_self()
                        return
                    _log(f"主文件变了 {mains}（不在 launcher 下，无法自动重启）")
                if rel:
                    ok = _reload_modules(rel)
                    _log(f"热加载模块 {ok}")
                if other:
                    _log(f"有改动但未登记热加载的模块：{other}（改了可能要重启）")
            if web:
                _push({"type": "reload", "why": "web"})
                _log(f"前端资源变了 {len(web)} 个 → 推 reload")
        except Exception as exc:  # noqa: BLE001
            _log(f"watch err: {type(exc).__name__}: {exc}")


def start() -> str:
    """启动热加载监视线程（幂等）。"""
    if _STATE.get("thread") and _STATE["thread"].is_alive():
        return "running"
    t = threading.Thread(target=_loop, name="dive-hot", daemon=True)
    _STATE["thread"] = t
    t.start()
    return "started"


def status() -> Dict[str, Any]:
    return {"enabled": _enabled(), "alive": bool(_STATE.get("thread") and _STATE["thread"].is_alive()),
            "reloadable": sorted(RELOADABLE), "main_files": sorted(MAIN_FILES),
            "log": _STATE["log"][-12:]}


def reload_now() -> Dict[str, Any]:
    """手动热重载（控制口 /reload）：重载可热加载的那些 + 通知前端刷新。"""
    names = [p.stem for p in HERE.glob("*.py") if p.stem in RELOADABLE]
    ok = _reload_modules(names)
    _push({"type": "reload", "why": "manual"})
    _log(f"手动热重载：{ok}")
    return {"ok": True, "reloaded": ok}
