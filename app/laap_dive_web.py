# -*- coding: utf-8 -*-
"""LAAP-dive 的浏览器：Playwright 托管（看得见、点得动、读得懂）。

两层：
  BrowserHost    —— 一个后台线程独占 Playwright（sync API 必须在同一线程里），
                    网关的 browser_* 工具排着队调它。persistent context 带自己的 profile，
                    登录过一次下次还在。
  run_agent_task —— 给慢脑工人用的「浏览器子智能体」：给它一句目标（"去B站搜流浪地球
                    然后点第一个视频，告诉我标题"），它自己看页面、点、打字、读，最后答一句。

对外工具（网关用）：
  browser_goto(url) / browser_click(target) / browser_type(target, text, enter)
  browser_read(max_chars) / browser_look(question) / browser_back() / browser_close()
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

import requests

import laap_dive_settings as S
import laap_dive_vision as V

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
SHOT_DIR = STATE / "dive-shots"
DEFAULT_BROWSER = r"I:\ms-playwright\chromium-1234\chrome-win64\chrome.exe"
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", r"I:\ms-playwright")


def _new_sync_pw():
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    return sync_playwright().start()


def _launch_ctx(pw, profile_dir: Path, headless: bool):
    """优先用本机那份 chromium（别下新的）；没有就退回 playwright 自带的。"""
    profile_dir.mkdir(parents=True, exist_ok=True)
    exe = os.environ.get("LAAP_BROWSER_EXE") or DEFAULT_BROWSER
    kw: dict = {"user_data_dir": str(profile_dir), "headless": headless, "viewport": {"width": 1280, "height": 860}}
    kw["args"] = ["--no-first-run", "--no-default-browser-check", "--disable-blink-features=AutomationControlled"]
    if Path(exe).exists():
        kw["executable_path"] = exe
    return pw.chromium.launch_persistent_context(**kw)


def _active_page(ctx):
    """始终把「最新的那页」当活动页（点了链接开了新标签，就跟着过去）。"""
    pages = [p for p in ctx.pages if not p.is_closed()]
    if not pages:
        return ctx.new_page()
    return pages[-1]


def _select_locator(page, target: str):
    """按「像选择器 → 链接/按钮 → 文字」的顺序找一个看得见的元素。找不到返回 (None, 试过什么)。"""
    t = (target or "").strip()
    if not t:
        return None, "target 为空"
    tried: list[str] = []

    def _first_visible(loc):
        try:
            n = loc.count()
        except Exception:  # noqa: BLE001
            return None
        for i in range(min(n, 8)):
            try:
                el = loc.nth(i)
                if el.is_visible():
                    return el
            except Exception:  # noqa: BLE001
                continue
        return None

    css_like = t.startswith((".", "#", "[", "/", "//")) or t.startswith("css=")
    if css_like:
        try:
            el = _first_visible(page.locator(t if not t.startswith("css=") else t[4:]))
            if el is not None:
                return el, "css"
            tried.append("css")
        except Exception:  # noqa: BLE001
            tried.append("css!")
    for role in ("link", "button", "tab", "menuitem"):
        try:
            loc = page.get_by_role(role, name=t)
            el = _first_visible(loc)
            if el is not None:
                return el, role
            tried.append(role)
        except Exception:  # noqa: BLE001
            continue
    try:
        el = _first_visible(page.get_by_text(t, exact=False))
        if el is not None:
            return el, "text"
        tried.append("text")
    except Exception:  # noqa: BLE001
        tried.append("text!")
    try:
        el = _first_visible(page.get_by_placeholder(t, exact=False))
        if el is not None:
            return el, "placeholder"
        tried.append("placeholder")
    except Exception:  # noqa: BLE001
        pass
    return None, ",".join(tried)


def _page_summary(page, max_chars: int = 1200) -> str:
    try:
        title = page.title() or ""
    except Exception:  # noqa: BLE001
        title = ""
    try:
        body = page.inner_text("body", timeout=5000)
    except Exception:  # noqa: BLE001
        body = ""
    text = " ".join((body or "").split())
    if len(text) > max_chars:
        text = text[:max_chars] + "…"
    return f"【{title}】{page.url}\n{text}"


class BrowserHost:
    """一个后台线程里的浏览器。所有方法阻塞直到结果回来（调用方在线程池里等，不占事件循环）。"""

    def __init__(self, profile_dir: Optional[Path] = None, headless: Optional[bool] = None):
        self.profile_dir = profile_dir or (STATE / "dive-browser-profile")
        self.headless = headless
        self._q: queue.Queue = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._state: dict = {"pw": None, "ctx": None}

    # ── 线程 ──
    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="dive-browser", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            fn, box, done = self._q.get()
            try:
                box["result"] = fn()
            except Exception as exc:  # noqa: BLE001
                box["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                done.set()

    def _run(self, fn: Callable[[], Any], timeout: float = 45.0) -> Any:
        self._ensure_thread()
        box: dict = {}
        done = threading.Event()
        self._q.put((fn, box, done))
        if not done.wait(timeout):
            raise TimeoutError(f"浏览器操作超时（{timeout:.0f}s）")
        if "error" in box:
            raise RuntimeError(box["error"])
        return box.get("result")

    # ── 页面 ──
    def _page(self):
        st = self._state
        if st["ctx"] is None:
            pw = _new_sync_pw()
            headless = self.headless if self.headless is not None else bool((S.load().get("browser") or {}).get("headless", False))
            ctx = _launch_ctx(pw, self.profile_dir, headless)
            ctx.set_default_timeout(8000)
            st.update({"pw": pw, "ctx": ctx})
        return _active_page(st["ctx"])

    # ── 操作（同步；外部通过 _run 调）──
    def _goto(self, url: str) -> str:
        page = self._page()
        u = url if "://" in url else "https://" + url
        page.goto(u, wait_until="domcontentloaded", timeout=25000)
        time.sleep(0.6)
        page = _active_page(self._state["ctx"])
        return f"已打开「{page.title()}」 {page.url}"

    def _click(self, target: str) -> str:
        page = self._page()
        el, how = _select_locator(page, target)
        if el is None:
            return f"页面上没找到「{target}」（试了 {how}）。先用 browser_read 看看页面里有什么。"
        n_before = len(self._state["ctx"].pages)
        el.click(timeout=6000)
        time.sleep(1.0)
        ctx = self._state["ctx"]
        if len(ctx.pages) > n_before:
            try:
                _active_page(ctx).wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
        page = _active_page(ctx)
        return f"已点击「{target}」（{how}）→ 现在在「{page.title()}」 {page.url}"

    def _type(self, target: str, text: str, enter: bool) -> str:
        page = self._page()
        if target:
            el, how = _select_locator(page, target)
            if el is None:
                # 常见输入框：input[type=search] / textarea / contenteditable
                for sel in ("input[type=search]", "input[type=text]", "textarea", "[contenteditable=true]"):
                    try:
                        loc = page.locator(sel).first
                        if loc.count() and loc.is_visible():
                            el, how = loc, sel
                            break
                    except Exception:  # noqa: BLE001
                        continue
            if el is None:
                return f"没找到输入框「{target}」。"
            try:
                el.fill(str(text), timeout=5000)
            except Exception:  # noqa: BLE001
                el.click(timeout=3000)
                page.keyboard.type(str(text))
        else:
            page.keyboard.type(str(text))
            how = "键盘"
        if enter:
            page.keyboard.press("Enter")
            time.sleep(1.2)
            page = _active_page(self._state["ctx"])
            return f"已输入并回车（{how}）→ 现在在「{page.title()}」 {page.url}"
        return f"已输入（{how}）。"

    def _read(self, max_chars: int) -> str:
        return _page_summary(self._page(), max(200, min(int(max_chars or 1200), 3000)))

    def _shot(self, question: str) -> str:
        page = self._page()
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        p = SHOT_DIR / f"web-{time.strftime('%H%M%S')}.jpg"
        page.screenshot(path=str(p), type="jpeg", quality=70)
        desc = V.see_image(str(p), (question or "").strip() or "这个网页现在显示的是什么？有没有弹窗、报错或要点的按钮？")
        return f"{desc}\n（{page.title()} · {page.url}）"

    def _back(self) -> str:
        page = self._page()
        page.go_back(wait_until="domcontentloaded", timeout=15000)
        time.sleep(0.4)
        return f"后退到「{page.title()}」 {page.url}"

    def _status(self) -> str:
        ctx = self._state.get("ctx")
        if ctx is None:
            return "浏览器还没开过。"
        page = _active_page(ctx)
        return f"浏览器开着：{len(ctx.pages)} 个标签，当前「{page.title()}」 {page.url}"

    def _close(self) -> str:
        st = self._state
        try:
            if st.get("ctx") is not None:
                st["ctx"].close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if st.get("pw") is not None:
                st["pw"].stop()
        except Exception:  # noqa: BLE001
            pass
        st.update({"pw": None, "ctx": None})
        return "浏览器关了。"

    # ── 对外（线程安全）──
    def goto(self, url: str) -> str:
        return self._run(lambda: self._goto(url))

    def click(self, target: str) -> str:
        return self._run(lambda: self._click(target))

    def type(self, target: str, text: str, enter: bool = False) -> str:
        return self._run(lambda: self._type(target, text, enter))

    def read(self, max_chars: int = 1200) -> str:
        return self._run(lambda: self._read(max_chars))

    def look(self, question: str = "") -> str:
        return self._run(lambda: self._shot(question))

    def back(self) -> str:
        return self._run(lambda: self._back())

    def status(self) -> str:
        return self._run(lambda: self._status())

    def close(self) -> str:
        return self._run(lambda: self._close())


_HOST: Optional[BrowserHost] = None


def host() -> BrowserHost:
    global _HOST
    if _HOST is None:
        _HOST = BrowserHost()
    return _HOST


# ───────────────────────── 浏览器子智能体（慢脑 worker 用） ─────────────────────────

_AGENT_SYS = """你是 Aris 的浏览器子智能体：用 Playwright 浏览器替 lorry 把网页上的事办完。
规则：
- 先看再动：不确定页面长什么样，就先 browser_read 或 browser_look。
- 每次只做一步，看清结果再做下一步。最多 %d 步。
- 目标达成后调 done，用一两句中文说结果（标题、链接、数字这类具体信息）。
- 失败了就老实说卡在哪，不要编。"""


def _agent_tools() -> list[dict]:
    def fn(name, desc, props, req):
        return {"type": "function", "function": {"name": name, "description": desc,
                "parameters": {"type": "object", "properties": props, "required": req}}}

    S_ = {"type": "string"}
    return [
        fn("browser_goto", "打开网址", {"url": S_}, ["url"]),
        fn("browser_click", "点击元素：给可见文字（链接/按钮名字）或 CSS 选择器", {"target": S_}, ["target"]),
        fn("browser_type", "往输入框里打字：target 是输入框的占位文字/label；enter=true 打完回车", {"target": S_, "text": S_, "enter": {"type": "boolean"}}, ["text"]),
        fn("browser_read", "读当前页面的文字（前 N 字）", {"max_chars": {"type": "integer"}}, []),
        fn("browser_look", "看一眼当前网页的截图并回答一个问题（视觉）", {"question": S_}, []),
        fn("browser_back", "后退一页", {}, []),
        fn("done", "做完了，交回结论", {"answer": S_}, ["answer"]),
    ]


def _llm_chat(messages: list[dict], tools: list[dict], timeout: float = 60.0) -> dict:
    cfg = S.load().get("vision") or {}
    base = str(cfg.get("base") or "https://api.deepseek.com/v1").rstrip("/")
    model = str(cfg.get("model") or "deepseek-flash")
    key = S.effective_vision_key()
    body = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto", "max_tokens": 2200}
    r = requests.post(base + "/chat/completions", headers={"Authorization": "Bearer " + key}, json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]


def run_agent_task(goal: str, max_steps: int = 12, time_limit: float = 300.0,
                   headless: Optional[bool] = None) -> tuple[bool, str]:
    """同步跑完一句浏览器任务。返回 (成功?, 结论)。"""
    t0 = time.time()
    h = BrowserHost(profile_dir=STATE / "dive-browser-agent", headless=headless)
    tools = _agent_tools()

    def call(name: str, args: dict) -> str:
        if name == "browser_goto":
            return h.goto(args.get("url") or "")
        if name == "browser_click":
            return h.click(args.get("target") or "")
        if name == "browser_type":
            return h.type(args.get("target") or "", args.get("text") or "", bool(args.get("enter")))
        if name == "browser_read":
            return h.read(int(args.get("max_chars") or 1200))
        if name == "browser_look":
            return h.look(args.get("question") or "")
        if name == "browser_back":
            return h.back()
        return f"没有这个工具：{name}"

    msgs: list[dict] = [{"role": "system", "content": _AGENT_SYS % max_steps},
                        {"role": "user", "content": "目标：" + (goal or "")}]
    answer = ""
    ok = False
    steps = 0
    try:
        while steps < max_steps and time.time() - t0 < time_limit:
            steps += 1
            try:
                m = _llm_chat(msgs, tools)
            except Exception as exc:  # noqa: BLE001
                return False, f"模型调用失败：{type(exc).__name__}: {exc}"
            tcs = m.get("tool_calls") or []
            if not tcs:
                answer = (m.get("content") or "").strip()
                ok = bool(answer)
                break
            msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs})
            for tc in tcs:
                nm = (tc.get("function") or {}).get("name") or ""
                try:
                    args = json.loads((tc.get("function") or {}).get("arguments") or "{}")
                except Exception:  # noqa: BLE001
                    args = {}
                if nm == "done":
                    answer = str(args.get("answer") or "").strip() or "做完了"
                    ok = True
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id"), "content": "ok"})
                    break
                try:
                    res = call(nm, args)
                except Exception as exc:  # noqa: BLE001
                    res = f"执行出错：{type(exc).__name__}: {exc}"
                msgs.append({"role": "tool", "tool_call_id": tc.get("id"), "content": str(res)[:2200]})
            if ok:
                break
        if not answer:
            answer = f"跑了 {steps} 步还没做完就停了（超步数或超时）。"
    finally:
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass
    return ok, answer


# ───────────────────────── 网关工具层（同步函数，跑在 to_thread 里） ─────────────────────────

def browser_goto(url: str) -> str:
    if not S.enabled("browser"):
        return "浏览器能力被关了（右键设置里打开）。"
    try:
        return host().goto(str(url or "").strip())
    except Exception as exc:  # noqa: BLE001
        return f"浏览器打开失败：{type(exc).__name__}: {exc}"


def browser_click(target: str) -> str:
    try:
        return host().click(str(target or "").strip())
    except Exception as exc:  # noqa: BLE001
        return f"点击失败：{type(exc).__name__}: {exc}"


def browser_type(text: str, target: str = "", enter: bool = False) -> str:
    try:
        return host().type(str(target or "").strip(), str(text or ""), bool(enter))
    except Exception as exc:  # noqa: BLE001
        return f"输入失败：{type(exc).__name__}: {exc}"


def browser_read(max_chars: int = 1200) -> str:
    try:
        return host().read(int(max_chars or 1200))
    except Exception as exc:  # noqa: BLE001
        return f"读页面失败：{type(exc).__name__}: {exc}"


def browser_look(question: str = "") -> str:
    try:
        return host().look(str(question or ""))
    except Exception as exc:  # noqa: BLE001
        return f"看网页失败：{type(exc).__name__}: {exc}"


def browser_back() -> str:
    try:
        return host().back()
    except Exception as exc:  # noqa: BLE001
        return f"后退失败：{type(exc).__name__}: {exc}"


def browser_close() -> str:
    try:
        return host().close()
    except Exception as exc:  # noqa: BLE001
        return f"关浏览器失败：{type(exc).__name__}: {exc}"


if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "goto":
        print(browser_goto(sys.argv[2]))
        print(browser_read(400))
    elif cmd == "agent":
        ok, ans = run_agent_task(" ".join(sys.argv[2:]))
        print("OK" if ok else "FAIL", ans)
    else:
        print("用法: goto <url> | agent <goal>")
