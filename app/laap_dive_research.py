# -*- coding: utf-8 -*-
"""LAAP-dive 的「探索研究模式」——像学者那样做一篇长文（不是一次问答）。

为什么不是「把 prompt 写长一点」：
  一次问答里模型能写多长，取决于它这一轮「被允许想多久」；要万字级、带引文、
  经得起追问的长文，靠的是**过程结构**而不是形容词。这里把研究拆成五段：

    ① 立题 plan     —— 拆大纲、定论点、给每节配检索词
    ② 取证 evidence —— 按节的检索词去搜、去抓原文，剪成证据条目（编号 S1…）
    ③ 写作 write    —— 一节一节写；每节只看「跟这节相关」的那部分证据（动态上下文）
    ④ 审稿 critique —— 通读全稿挑硬伤（无据断言 / 逻辑跳步 / 缺反方 / 口径不清）
    ⑤ 修订 revise   —— 只重写有硬伤的节；审稿说要补证，就再搜一轮补进来（回头再取证）

「动态上下文」（第 ③ 段的要紧处）：
  不是把全部材料一股脑塞进 prompt —— 那样越长越糊。每写一节，现组一份上下文：
    任务与大纲（含哪些节写完、哪些待写）
    → 已写各节的一句话要点（滚动摘要，代替全文）
    → 本节证据：按「和本节检索词的重合度」排序，装到字符预算为止（budget 可调）
  也就是：写第 6 节时，第 1 节的全文早就离开上下文了，但它留下的要点还在。

成稿落盘：_state/dive-research/<id>.md（+ .json 元数据）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import requests

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LAAP_DIVE_STATE_DIR") or (HERE / "_state"))
RESEARCH_DIR = Path(os.environ.get("LAAP_DIVE_RESEARCH_DIR") or (STATE / "dive-research"))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/151.0 Safari/537.36")

# 三档深度：节数、每节字数、来源预算、证据字符预算
DEPTHS: Dict[str, Dict[str, Any]] = {
    "quick": {"label": "快研", "sections": 3, "words": 700, "max_tokens": 3200, "sources": 12,
              "queries_per_section": 1, "per_query": 2, "budget": 4200, "revise": False, "temperature": 0.45},
    "standard": {"label": "标准", "sections": 5, "words": 1200, "max_tokens": 5200, "sources": 20,
                 "queries_per_section": 2, "per_query": 2, "budget": 6200, "revise": True, "temperature": 0.45},
    "deep": {"label": "深研", "sections": 7, "words": 1800, "max_tokens": 8200, "sources": 34,
             "queries_per_section": 2, "per_query": 3, "budget": 8600, "revise": True, "temperature": 0.5},
}

# 研究用的写作口径（学者体，不是客服体）
SCHOLAR = """你现在是研究写作引擎（不是聊天助手）。你要交的是一篇能被同行挑毛病却挑不动的研究稿。

写作纪律（硬要求）：
1. 有据才断：事实性论断后面挂引文编号 [S3]；没有证据支撑的，要么写成「推断」并点明依据，要么不写。绝不编造来源、作者、年份、数字。
2. 立论先分层：先界定概念与口径（本文在什么意义上使用这个词、边界在哪），再给论证。区分「已证实 / 主流推断 / 本文猜想」三层。
3. 论证要能被反驳：每节至少给出一个最强反方（steelman），并说明为什么本文立场仍可站住，或承认其成立的条件。
4. 抽象必落地：关键抽象论断后面跟一个具体例子、数字或机制链条，哪怕一句话。
5. 不用客服腔、不用「首先其次最后」式套话、不用 emoji；可以有小标题、列表、必要的公式或伪代码。
6. 只写这一节要求的内容，不要写「总结」或「接下来」式过渡句（后面由系统拼装）。
7. 输出 Markdown，用 `## ` 级别的节标题可以省略（系统会加），直接写正文即可。"""


# ────────────────────────── 任务表（内存 + 最近落盘） ──────────────────────────

_TASKS: Dict[str, Dict[str, Any]] = {}
_TLOCK = threading.Lock()


def _now() -> float:
    return time.time()


def _emit(obj: dict) -> None:
    """把事件推给客户端（网关的 WS 广播；没有订阅者就 silent）。"""
    try:
        import laap_dive_events as EV  # noqa: PLC0415
        EV.push(obj)
    except Exception:  # noqa: BLE001
        pass


def _snip(s: str, n: int = 160) -> str:
    t = re.sub(r"\s+", " ", str(s or "")).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def _set(tid: str, **kw: Any) -> None:
    with _TLOCK:
        t = _TASKS.setdefault(tid, {"id": tid, "log": []})
        t.update(kw)
        if kw.get("log_line"):
            t.setdefault("log", []).append({"t": round(_now(), 1), "line": str(kw["log_line"])})
            t.pop("log_line", None)


def _logline(tid: str, line: str) -> None:
    _set(tid, log_line=line, stage_line=line)


def get(tid: str) -> Dict[str, Any]:
    with _TLOCK:
        t = _TASKS.get(tid)
        return dict(t) if t else {}


def list_recent(n: int = 12) -> List[Dict[str, Any]]:
    with _TLOCK:
        rows = [dict(t) for t in _TASKS.values()]
    rows.sort(key=lambda r: r.get("started") or 0, reverse=True)
    return [{"id": r.get("id"), "q": r.get("q"), "status": r.get("status"),
             "title": r.get("title"), "ts": r.get("started"), "path": (r.get("result") or {}).get("path")}
            for r in rows[:n]]


# ────────────────────────── 模型调用 ──────────────────────────

def _cands(role: str = "brain", model: str = "") -> List[Dict[str, str]]:
    """研究用候选链：研究模型（显式/设置）→ brain 候选链。"""
    import laap_dive_roles as RL  # noqa: PLC0415
    out: List[Dict[str, str]] = []
    seen = set()
    base_c = RL.candidates(role) or []
    want = str(model or "").strip()
    if not want:
        try:
            import laap_dive_settings as S  # noqa: PLC0415
            want = str(((S.load().get("research") or {}).get("model") or "")).strip()
        except Exception:  # noqa: BLE001
            want = ""
    if want and base_c:
        head = dict(base_c[0])
        head["model"] = want
        head["source"] = "research:" + want
        out.append(head)
        seen.add((head["base"], head["model"]))
    for c in base_c:
        k = (c.get("base"), c.get("model"))
        if k in seen:
            continue
        seen.add(k)
        out.append(c)
    return out


def _chat(messages: List[Dict[str, Any]], max_tokens: int = 2000, temperature: float = 0.45,
          model: str = "", timeout: float = 180.0, _tries: int = 0) -> Dict[str, Any]:
    """一次非流式补全：顺着候选链试，返回 {"text","model","usage","ms"}；全失败抛 RuntimeError。

    带了思考过程的模型，completion 额度包括 reasoning tokens：额度给少了会 finish=length 且 content 为空。
    所以碰到 length 空回复 → 直接把额度翻倍再试（封顶 12000），而不是直接当失败。"""
    cands = _cands("brain", model)
    if not cands:
        raise RuntimeError("没有可用的模型路线")
    err = ""
    t0 = _now()
    for c in cands:
        body = {"model": c["model"], "messages": messages, "temperature": float(temperature),
                "max_tokens": int(max_tokens)}
        # v4-pro 默认高推理档：实测一个 400 字的回答就花 50s、completion 2000 全被 reasoning 吃光（finish=length 空回复）；
        # 降到 low 档 → 17s 出正文。研究流程有十几轮调用，不快不行。
        if "pro" in str(c["model"]).lower():
            body["reasoning_effort"] = "low"
        try:
            r = requests.post(c["base"].rstrip("/") + "/chat/completions",
                              headers={"Authorization": "Bearer " + (c.get("api_key") or "")},
                              json=body, timeout=(6, timeout))
        except Exception as exc:  # noqa: BLE001
            err = f"{c['source']}:{c['model']} {type(exc).__name__}: {exc}"
            continue
        if r.status_code == 200:
            d = r.json()
            ch = (d.get("choices") or [{}])[0]
            m = ch.get("message") or {}
            txt = str(m.get("content") or "").strip()
            if not txt:
                fr = ch.get("finish_reason")
                if fr == "length" and _tries < 2 and int(max_tokens) < 16000:
                    return _chat(messages, max_tokens=min(16000, int(max_tokens) * 2),
                                 temperature=temperature, model=model, timeout=timeout, _tries=_tries + 1)
                err = f"{c['source']}:{c['model']} 空回复（finish={fr}）"
                continue
            return {"text": txt, "model": c["model"], "usage": d.get("usage") or {},
                    "ms": int((_now() - t0) * 1000)}
        err = f"{c['source']}:{c['model']} HTTP {r.status_code}: {r.text[:160]}"
        if r.status_code == 400:
            # 请求本身的问题（参数/上下文）——换模型也一样，别再瞎试
            break
    raise RuntimeError(err or "模型没回话")


def _extract_json(text: str) -> Optional[dict]:
    """从模型回复里挖出第一个 JSON 对象（容忍 ```json 围栏与前后废话）。"""
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s.strip())
    try:
        v = json.loads(s)
        if isinstance(v, dict):
            return v
    except Exception:  # noqa: BLE001
        pass
    i = s.find("{")
    while i != -1:
        depth = 0
        for j in range(i, len(s)):
            if s[j] == "{":
                depth += 1
            elif s[j] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        v = json.loads(s[i:j + 1])
                        if isinstance(v, dict):
                            return v
                    except Exception:  # noqa: BLE001
                        break
        i = s.find("{", i + 1)
    return None


# ────────────────────────── 取证：搜 + 抓 + 剪 ──────────────────────────

_SESSION = None
_SLK = threading.Lock()


def _http() -> "requests.Session":
    global _SESSION
    with _SLK:
        if _SESSION is None:
            s = requests.Session()
            s.trust_env = False          # 本机系统代理是死的（127.0.0.1:17898），一律直连
            s.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6"})
            _SESSION = s
        return _SESSION


def _parse_search(text: str) -> List[Dict[str, str]]:
    """web_search 的文本 → [{title, url, snip}]。行形如 `1. 标题｜摘要｜https://…`。"""
    out: List[Dict[str, str]] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^\d+[.、)]\s*(.*)$", line)
        body = m.group(1) if m else line
        parts = [p.strip() for p in body.split("｜")]
        url = ""
        if parts and parts[-1].startswith(("http://", "https://")):
            url = parts.pop()
        title = parts[0] if parts else ""
        snip = " ".join(parts[1:]) if len(parts) > 1 else ""
        if title:
            out.append({"title": title[:120], "url": url, "snip": snip[:300]})
    return out


def _html_to_text(html: str) -> str:
    try:
        from bs4 import BeautifulSoup  # noqa: PLC0415
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form"]):
            tag.decompose()
        ps = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        body = "\n".join(x for x in ps if len(x) >= 30)
        if len(body) < 400:
            body = soup.get_text("\n", strip=True)
        return body
    except Exception:  # noqa: BLE001
        return re.sub(r"<[^>]+>", " ", html or "")


def _fetch_text(url: str, timeout: float = 7.0, limit: int = 6000) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""
    # ① DeepSeek Web Fetch：直接回 markdown，干净、不被反爬拦（1s 内）。开 dssearch 才走
    try:
        import laap_dive_ds as _DS  # noqa: PLC0415
        if _DS.enabled("dssearch", True):
            _t = _DS.fetch_text(url, limit=limit, timeout=max(12.0, timeout + 8))
            if _t and len(_t) >= 120:
                return _t[:limit].strip()
    except Exception:  # noqa: BLE001
        pass
    try:
        r = _http().get(url, timeout=(3.0, timeout))
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "html" not in ctype and "text" not in ctype and "json" not in ctype and ctype:
            return ""
        r.encoding = r.apparent_encoding if (r.encoding or "").lower() in ("iso-8859-1", "") else r.encoding
        txt = _html_to_text(r.text[:400000])
        txt = re.sub(r"[ \t\u3000]+", " ", txt)
        txt = re.sub(r"\n{3,}", "\n\n", txt)
        return txt[:limit].strip()
    except Exception:  # noqa: BLE001
        return ""


def _terms(q: str) -> List[str]:
    """检索词 → 关键词集（中文取 2-gram，英文取词）。用于证据相关性打分与摘录切窗。"""
    s = str(q or "").lower()
    words = re.findall(r"[a-z0-9][a-z0-9\-\.]{1,}", s)
    cjk = re.findall(r"[\u4e00-\u9fff]+", s)
    grams: List[str] = []
    for seg in cjk:
        if len(seg) == 1:
            grams.append(seg)
        for i in range(len(seg) - 1):
            grams.append(seg[i:i + 2])
    return list(dict.fromkeys(words + grams))[:40]


def _excerpt(text: str, terms: Iterable[str], size: int = 700) -> str:
    """从长文里剪一段最贴题（含关键词多）的连续文本。"""
    t = str(text or "").strip()
    if len(t) <= size:
        return t
    ts = list(terms)
    best, best_score, step = 0, -1, max(200, size // 2)
    for i in range(0, max(1, len(t) - size + 1), step):
        win = t[i:i + size].lower()
        sc = sum(1 for k in ts if k and k in win)
        if sc > best_score:
            best, best_score = i, sc
    return t[best:best + size].strip()


class Evidence:
    """一条证据（一个网页里剪出来的一段）。"""

    __slots__ = ("sid", "url", "title", "text", "section", "query", "terms")

    def __init__(self, sid: str, url: str, title: str, text: str, section: int, query: str) -> None:
        self.sid = sid
        self.url = url
        self.title = title
        self.text = text
        self.section = section
        self.query = query
        self.terms = _terms(query + " " + title)

    def line(self) -> str:
        return f"[{self.sid}] {self.title}（{self.url or '无链接'}）：{self.text}"

    def ref(self) -> str:
        return f"[{self.sid}] {self.title}. {self.url or '（检索摘要，无固定链接）'}"


# ────────────────────────── 动态上下文（WorkSet） ──────────────────────────


class WorkSet:
    """写一节时，现组一份「只跟这节有关」的上下文。

    - 证据池是全量（可能几十条），但进 prompt 的只有按相关性挑出来的那几条、装到预算为止；
    - 前文只留每节的一句话要点（digest），不留全文 —— 这样写第 7 节时不会被第 1 节的
      原文挤占预算，又不会忘了前面下过什么判断；
    - 大纲里标出「写完 / 待写」，让模型知道自己在整篇里的位置。
    """

    def __init__(self, question: str, cfg: Dict[str, Any]) -> None:
        self.question = question
        self.cfg = cfg
        self.evidence: List[Evidence] = []
        self.by_sid: Dict[str, Evidence] = {}
        self.outline: List[Dict[str, Any]] = []
        self.drafts: Dict[int, str] = {}
        self.digests: Dict[int, str] = {}
        self.thesis = ""
        self.title = ""
        self._n = 0

    # 证据
    def add_evidence(self, url: str, title: str, text: str, section: int, query: str) -> Optional[Evidence]:
        if not text:
            return None
        if any(e.url and e.url == url and e.section == section for e in self.evidence):
            return None
        if any(e.url and e.url == url for e in self.evidence):
            return None
        self._n += 1
        ev = Evidence(f"S{self._n}", url, title, text, section, query)
        self.evidence.append(ev)
        self.by_sid[ev.sid] = ev
        return ev

    # 选取
    def pick(self, i: int, budget: Optional[int] = None, extra_terms: str = "") -> List[Evidence]:
        budget = int(budget if budget is not None else self.cfg.get("budget", 5000))
        sec = self.outline[i] if 0 <= i < len(self.outline) else {}
        sec_terms = _terms(" ".join([str(sec.get("h") or ""), str(sec.get("goal") or ""),
                                     " ".join(sec.get("queries") or [])]) + " " + extra_terms)
        ranked = sorted(
            self.evidence,
            key=lambda e: (-(sum(1 for t in sec_terms if t in (e.title + " " + e.text).lower())
                             + (4 if e.section == i else 0)), e.section),
        )
        out: List[Evidence] = []
        used = 0
        for ev in ranked:
            ln = len(ev.text)
            if used + ln > budget and out:
                continue
            out.append(ev)
            used += ln
            if used >= budget:
                break
        # 引用编号按 sid 的数字排序，读起来顺眼
        out.sort(key=lambda e: int(e.sid[1:]))
        return out

    def outline_block(self) -> str:
        rows = []
        for i, sec in enumerate(self.outline):
            mark = "✅已写" if i in self.drafts else "⬜待写"
            rows.append(f"{i + 1}. [{mark}] {sec.get('h')} —— {sec.get('goal')}")
        return "\n".join(rows)

    def digests_block(self) -> str:
        if not self.digests:
            return "（还没有写完的节）"
        rows = []
        for i, v in sorted(self.digests.items()):
            h = self.outline[i].get("h") if 0 <= i < len(self.outline) else ""
            rows.append(f"- 第{i + 1}节《{h}》：{v}")
        return "\n".join(rows)

    def build_context(self, i: int, budget: Optional[int] = None, extra_terms: str = "") -> str:
        sec = self.outline[i]
        evs = self.pick(i, budget, extra_terms)
        lines = [f"[研究题目] {self.title or self.question}",
                 f"[核心论点] {self.thesis or '（未定，见大纲）'}",
                 "[大纲]\n" + self.outline_block(),
                 "[前文要点（每节一句话，不是全文）]\n" + self.digests_block(),
                 f"[本节] 第{i + 1}节《{sec.get('h')}》：{sec.get('goal')}",
                 "[本节可用证据]（只能引用这些编号，绝不可编造来源）"]
        lines += [f"[{e.sid}]｜{e.title}｜{e.url}\n{e.text}" for e in evs] if evs else ["（本节没有检索到证据 —— 不许编，凡事实性表述一律写成推断并说明「缺一手来源核实」）"]
        return "\n\n".join(lines)

    def all_refs_used(self, body: str) -> List[Evidence]:
        used = [e for e in self.evidence if re.search(r"\[" + e.sid + r"\]", body or "")]
        return sorted(used, key=lambda e: int(e.sid[1:]))


# ────────────────────────── ① 立题 ──────────────────────────

def _plan_prompt(q: str, cfg: Dict[str, Any]) -> str:
    n = int(cfg.get("sections") or 4)
    return (
        f"研究题目：{q}\n\n"
        "先立题：把题目拆成一篇有推进感的研究稿（问题界定 → 机理/现状 → 证据与比较 → 反驳与边界 → 结论与未决问题）。\n"
        f"只输出一个 JSON 对象，不要任何解释文字、不要代码围栏外的内容：\n"
        "{\n"
        '  "title": "准确而不浮夸的题目",\n'
        '  "thesis": "核心论点（一句话，允许被反驳）",\n'
        '  "keywords": ["关键词", "…"],\n'
        '  "sections": [\n'
        '    {"h": "节标题（不带编号）", "goal": "这节解决什么、论证什么（1-2 句）", '
        '"queries": ["检索词1", "检索词2"]}\n'
        "  ]\n"
        "}\n\n"
        f"硬要求：\n- 恰好 {n} 节；每节 queries 给 1-3 个，检索词要具体（专有名词 / 机构名 / 年份 / 英文原名），"
        "不要「最新进展」「研究报告」这类空词。\n- 不要写成并列清单（每节都在重新开始）；后文必须用到前文的结论。\n"
        "- goal 里写清「要回答的具体问题」。"
    )


def _fallback_outline(q: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    n = int(cfg.get("sections") or 4)
    base = [
        ("问题界定与口径", "把题目翻译成可回答的问题：本文在什么意义上使用关键概念、边界在哪。"),
        ("机理与现状", "查清该问题背后的机制链条与已有说法，指明各自的解释力边界。"),
        ("证据与比较", "摆出可核实的证据、数据或案例，并做横向比较。"),
        ("最强反驳与适用条件", "给出最强反方论证，说明本文立场在什么条件下仍成立或会失败。"),
        ("结论与未决问题", "收束论点，列出仍未解决的问题与可验证的下一步。"),
        ("延伸：相近领域的类比", "从相邻领域找可迁移的结构性类比，并说明类比的断点。"),
        ("附录：术语与争议", "列出术语定义与已知争议点。"),
    ]
    secs = [{"h": h, "goal": g, "queries": [q]} for h, g in base[:max(1, n)]]
    return {"title": q.strip()[:60], "thesis": "", "keywords": [], "sections": secs}


def _plan(q: str, cfg: Dict[str, Any], model: str = "") -> Dict[str, Any]:
    try:
        r = _chat([{"role": "system", "content": SCHOLAR},
                   {"role": "user", "content": _plan_prompt(q, cfg)}],
                  max_tokens=2400, temperature=0.3, model=model, timeout=120)
        d = _extract_json(r["text"]) or {}
        secs = d.get("sections") or []
        clean: List[Dict[str, Any]] = []
        for s in secs:
            if not isinstance(s, dict) or not s.get("h"):
                continue
            qs = s.get("queries") or []
            if isinstance(qs, str):
                qs = [qs]
            clean.append({"h": _snip(str(s.get("h")), 60), "goal": _snip(str(s.get("goal") or ""), 220),
                          "queries": [str(x)[:80] for x in qs if str(x).strip()][:3] or [q]})
        if len(clean) >= 2:
            if len(clean) > int(cfg.get("sections") or 7) + 1:
                clean = clean[: int(cfg["sections"])]
            kw = d.get("keywords") or []
            return {"title": _snip(str(d.get("title") or q), 80), "thesis": _snip(str(d.get("thesis") or ""), 200),
                    "keywords": [str(x)[:24] for x in kw if str(x).strip()][:8], "sections": clean}
    except Exception:  # noqa: BLE001
        pass
    return _fallback_outline(q, cfg)


# ────────────────────────── ② 取证 ──────────────────────────

def _gather(ws: WorkSet, i: int, queries: List[str], per_query: int = 1,
            log: Optional[Callable[[str], None]] = None) -> int:
    """给某一节搜 + 抓 + 剪。返回新增条目数。"""
    import concurrent.futures as _cf  # noqa: PLC0415
    import laap_dive_tools as DT  # noqa: PLC0415

    jobs: List[tuple] = []
    for qy in queries:
        try:
            text = DT.web_search(str(qy))
        except Exception:  # noqa: BLE001
            text = ""
        hits = _parse_search(text)[: max(1, per_query)]
        for h in hits:
            jobs.append((qy, h))
    added = 0

    def _one(job):
        qy, h = job
        terms = _terms(qy + " " + h.get("title", ""))
        body = _fetch_text(h.get("url") or "") if h.get("url") else ""
        if len(body) < 200:
            body = str(h.get("snip") or "")
        return qy, h, _excerpt(body, terms, 700)

    try:
        with _cf.ThreadPoolExecutor(max_workers=4) as ex:
            for qy, h, ex_text in ex.map(_one, jobs):
                if not ex_text:
                    continue
                if len(ws.evidence) >= int(ws.cfg.get("sources") or 16):
                    break
                if ws.add_evidence(h.get("url") or "", h.get("title") or "", ex_text, i, qy):
                    added += 1
    except Exception:  # noqa: BLE001
        pass
    if log:
        log(f"第{i + 1}节取证：{len(jobs)} 个候选 → 新增 {added} 条（共 {len(ws.evidence)} 条）")
    return added


# ────────────────────────── ③ 写作 ──────────────────────────

def _digest(text: str, n: int = 240) -> str:
    """一节的「一句话要点」：取开头一句＋一个中段要点，压成 240 字以内（前文轮动摘要用）。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(t) <= n:
        return t
    # 先取第一句（结论句常在这里）
    m = re.match(r"^(.{20,120}?[。！？.!?])", t)
    head = m.group(1) if m else t[:120]
    rest = t[len(head):]
    tail = rest[: max(0, n - len(head) - 1)].strip()
    return (head + " " + tail).strip()[:n]


_WRITE_TAIL = (
    "\n\n写这节时的硬要求：\n"
    "- 事实性断言后面挂 [S编号]（只能用上面列出的编号）；没有证据的写成推断并标明依据。\n"
    "- 至少给一个最强反方或用边界条件把结论限定住；至少一个具体例子/数字/机制链。\n"
    "- 直接写这节正文（Markdown 可用列表/小标题/公式），不要写开场白，不要写「接下来」「总结」式过渡。\n"
    "- 字数达不到宁可短一点，不要注水。"
)


def _write_section(ws: WorkSet, i: int, model: str = "", extra_terms: str = "",
                   extra_ctx: str = "") -> str:
    sec = ws.outline[i]
    words = int(ws.cfg.get("words") or 1200)
    ctx = ws.build_context(i, extra_terms=extra_terms)
    if extra_ctx:
        ctx = ctx + "\n\n" + extra_ctx
    prompt = (ctx + f"\n\n[任务] 只写第{i + 1}节《{sec.get('h')}》的正文，篇幅约 {words} 字（±15%）。"
              f"目标：{sec.get('goal')}" + _WRITE_TAIL)
    r = _chat([{"role": "system", "content": SCHOLAR}, {"role": "user", "content": prompt}],
              max_tokens=int(ws.cfg.get("max_tokens") or 2500),
              temperature=float(ws.cfg.get("temperature") or 0.45), model=model, timeout=240)
    return _trim_lead(r["text"])


def _heading_like(line: str) -> bool:
    """像「节标题」而不是正文首句：短、没有句号、是 Markdown 标题或「第N节：」「1. 」开头。"""
    head = str(line or "").strip()
    if not head or len(head) > 40 or "。" in head:
        return False
    if head.startswith("#"):
        return True
    if re.match(r"^第\s*[0-9一二三四五六七八九十]+\s*节([：:·.、\s]|$)", head):
        return True
    return bool(re.match(r"^\d+[\.、]\s*\S", head))


def _trim_lead(text: str) -> str:
    """模型偶尔会在正文前多带一行节标题（「## 3. …」「第 3 节：」）——剥掉，标题由系统拼。"""
    t = str(text or "").strip()
    lines = t.splitlines()
    while len(lines) > 1 and _heading_like(lines[0]):
        lines.pop(0)
    return "\n".join(lines).strip()


# ────────────────────────── ④ 审稿 ──────────────────────────

def _draft_body(ws: WorkSet) -> str:
    parts = []
    for i, sec in enumerate(ws.outline):
        d = ws.drafts.get(i)
        if d:
            parts.append(f"## {i + 1}. {sec.get('h')}\n\n{d}")
    return "\n\n".join(parts)


def _critique(ws: WorkSet, model: str = "") -> Dict[str, Any]:
    body = _draft_body(ws)
    prompt = (
        f"[研究题目] {ws.title or ws.question}\n[核心论点] {ws.thesis}\n\n"
        f"[待审稿件（共 {len(ws.drafts)} 节）]\n{body[:24000]}\n\n"
        "你是最挑剔的同行评审（匿名审稿）。只挑真正的硬伤，不夸语言。逐条检查：\n"
        "· 无据断言（没挂 [S] 编号却下了事实结论）\n"
        "· 逻辑跳步（前提接不上结论）、口径不清（同一个词前后不是一个意思）\n"
        "· 缺最强反方，或反方被写成稻草人\n"
        "· 证据与论点不匹配（引文并不支持那句论断）\n"
        "· 该补而未补的关键事实（给出应补的检索词）\n\n"
        "你只输出一个 JSON 对象（不要解释、不要代码围栏）：\n"
        '{"score": 0-10,"verdict": "一句话总评（≤60 字）",'
        '"issues": [{"section": 节号(1基),"severity":"high|mid|low","problem": "≤50 字","fix": "≤50 字"}],'
        '"extra_queries": ["需补证的检索词 0-2 个"]}\n'
        "issues 最多 6 条，只留最硬的。\n"
    )
    try:
        r = _chat([{"role": "system", "content": SCHOLAR},
                   {"role": "user", "content": prompt}],
                  max_tokens=4000, temperature=0.2, model=model, timeout=240)
        d = _extract_json(r["text"]) or {}
    except Exception as exc:  # noqa: BLE001
        return {"score": None, "verdict": f"审稿没跑成（{_snip(str(exc), 120)}）", "issues": [],
                "extra_queries": []}
    sc = d.get("score")
    try:
        sc = float(sc)
    except Exception:  # noqa: BLE001
        sc = None
    issues = []
    for it in (d.get("issues") or [])[:12]:
        if not isinstance(it, dict):
            continue
        try:
            sec = int(it.get("section") or 0)
        except Exception:  # noqa: BLE001
            sec = 0
        issues.append({"section": sec, "severity": str(it.get("severity") or "mid").lower()[:5],
                       "problem": _snip(str(it.get("problem") or ""), 240),
                       "fix": _snip(str(it.get("fix") or ""), 240)})
    eq = d.get("extra_queries") or []
    if isinstance(eq, str):
        eq = [eq]
    return {"score": sc, "verdict": _snip(str(d.get("verdict") or ""), 300), "issues": issues,
            "extra_queries": [str(x)[:80] for x in eq if str(x).strip()][:3]}


# ────────────────────────── ⑤ 修订 ──────────────────────────

def _rewrite_section(ws: WorkSet, i: int, issues: List[Dict[str, Any]], model: str = "",
                     extra_terms: str = "") -> str:
    sec = ws.outline[i]
    old = ws.drafts.get(i) or ""
    words = int(ws.cfg.get("words") or 1200)
    ctx = ws.build_context(i, extra_terms=extra_terms)
    notes = "\n".join(f"- [{it.get('severity')}] {it.get('problem')} → 改法：{it.get('fix')}"
                       for it in issues if it.get("problem")) or "- （无）"
    prompt = (
        ctx + "\n\n" + f"[待修订节] 第{i + 1}节《{sec.get('h')}》原稿：\n{old[:9000]}\n\n"
        f"[审稿意见（必须逐条解决）]\n{notes}\n\n"
        f"[任务] 重写这一节：保住原稿站得住的部分，按审稿意见改；篇幅约 {words} 字。只输出本节正文。"
        + _WRITE_TAIL
    )
    r = _chat([{"role": "system", "content": SCHOLAR}, {"role": "user", "content": prompt}],
              max_tokens=int(ws.cfg.get("max_tokens") or 2500),
              temperature=float(ws.cfg.get("temperature") or 0.45) + 0.05, model=model, timeout=240)
    return _trim_lead(r["text"])


# ────────────────────────── 成稿 ──────────────────────────

def _cjk_len(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", text or "")) + len(re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", text or "")) // 2


def _abstract(ws: WorkSet, model: str = "") -> str:
    body = _draft_body(ws)
    prompt = (
        f"[题目] {ws.title}\n[核心论点] {ws.thesis}\n[正文]\n{body[:16000]}\n\n"
        "写一段 180-260 字的学术摘要：问题、方法（靠什么材料与推理）、主要结论、局限。"
        "不要第一人称，不要夸词，不要引用编号以外的编造信息。只输出摘要正文。"
    )
    try:
        r = _chat([{"role": "system", "content": SCHOLAR}, {"role": "user", "content": prompt}],
                  max_tokens=1200, temperature=0.3, model=model, timeout=120)
        return str(r["text"]).strip()[:900]
    except Exception:  # noqa: BLE001
        return ""


def _assemble(ws: WorkSet, q: str, crit: Dict[str, Any], abstract: str, *,
              stats: Dict[str, Any], revise: bool = True) -> str:
    refs_used = ws.all_refs_used(_draft_body(ws))
    head = [f"# {ws.title or q}"]
    if ws.thesis:
        head.append(f"> **核心论点**：{ws.thesis}")
    if abstract:
        head.append("## 摘要\n\n" + abstract)
    if ws.outline and ws.outline[0].get("keywords"):
        head.append("**关键词**：" + " · ".join(ws.outline[0]["keywords"]))
    body = []
    for i, sec in enumerate(ws.outline):
        d = ws.drafts.get(i)
        if not d:
            continue
        body.append(f"## {i + 1}. {sec.get('h')}\n\n{d}")
    tail = []
    if refs_used:
        tail.append("## 参考文献（本文引用的证据）\n\n" + "\n".join(f"- {e.ref()}" for e in refs_used))
    sc = crit.get("score")
    sc_txt = (f"{sc:g}" if isinstance(sc, (int, float)) else "未评") + " / 10"
    path_txt = ("立题 → 分节取证 → 分节写作（动态上下文：每节只载入相关证据与该节之前的一句子要点）→ 通读审稿 → 定向修订"
                if revise else
                "立题 → 分节取证 → 分节写作（动态上下文：每节只载入相关证据与该节之前的一句子要点）；快研档不审稿")
    score_txt = (f"- 审稿评分：{sc_txt}；总评：{crit.get('verdict') or '—'}。\n"
                 if revise else "- 审稿：快研档跳过审稿与修订（标准/深研档才跑）。\n")
    method = (
        "## 方法与局限\n\n"
        f"- 研究路径：{path_txt}。\n"
        f"- 证据规模：检索词 {stats.get('queries', 0)} 组，入库证据 {len(ws.evidence)} 条，正文引用 {len(refs_used)} 条。\n"
        f"{score_txt}"
        "- 局限：证据来自公开网页检索（时间有限、非严格同行评议文献），数据与结论应以原始文献为准；"
        "本文对无一级来源的论断已在正文标明为推断。\n"
    )
    tail.append(method)
    if crit.get("issues"):
        rows = [f"- 第{it['section']}节 [{it['severity']}] {it['problem']}" for it in crit["issues"] if it.get("problem")]
        if rows:
            tail.append("## 审稿意见（保留可杢）\n\n" + "\n".join(rows[:10]))
    return "\n\n".join(head + body + tail) + "\n"


# ────────────────────────── 主流程 ──────────────────────────

def run(question: str, depth: str = "standard", model: str = "", tid: Optional[str] = None,
        emit: Optional[Callable[[dict], None]] = None) -> Dict[str, Any]:
    """跑一篇研究稿（同步）。返回成稿信息。"""
    q = (question or "").strip()
    if not q:
        raise ValueError("问题为空")
    cfg = DEPTHS.get(str(depth or "standard")) or DEPTHS["standard"]
    tid = tid or ("r-" + uuid.uuid4().hex[:8])
    t0 = _now()
    _set(tid, id=tid, q=q, depth=str(depth or "standard"), status="running", started=t0,
         progress=0.02, stage_line="立题…", log=[])

    def log(line: str) -> None:
        _logline(tid, line)

    try:
        # ① 立题
        log("① 立题：拆大纲、定论点、配检索词")
        pl = _plan(q, cfg, model)
        ws = WorkSet(q, cfg)
        ws.title = pl.get("title") or q
        ws.thesis = pl.get("thesis") or ""
        ws.outline = pl.get("sections") or []
        ws.outline[0]["keywords"] = pl.get("keywords") or []
        _set(tid, title=ws.title, progress=0.08, outline=[s.get("h") for s in ws.outline])

        # ② 取证（按节）
        nq = 0
        for i, sec in enumerate(ws.outline):
            qs = list(sec.get("queries") or [q])[:2]
            nq += len(qs)
            _gather(ws, i, qs, per_query=int(cfg.get("per_query") or 2), log=log)
            _set(tid, progress=0.08 + 0.22 * (i + 1) / max(1, len(ws.outline)),
                 stage_line=f"② 取证：第{i + 1}/{len(ws.outline)} 节，已入 {len(ws.evidence)} 条")

        # ③ 写作（逐节；写完一节→只留一句话要点给后面的节）
        for i, sec in enumerate(ws.outline):
            _set(tid, stage_line=f"③ 写作：第{i + 1}/{len(ws.outline)} 节《{sec.get('h')}》",
                 progress=0.30 + 0.45 * i / max(1, len(ws.outline)))
            ws.drafts[i] = _write_section(ws, i, model)
            ws.digests[i] = _digest(ws.drafts[i])
            log(f"写完第{i + 1}节：{_cjk_len(ws.drafts[i])} 字")

        # ④ 审稿
        crit: Dict[str, Any] = {"score": None, "verdict": "", "issues": [], "extra_queries": []}
        if cfg.get("revise"):
            _set(tid, stage_line="④ 审稿：通读全稿挑硬伤", progress=0.76)
            crit = _critique(ws, model)
            log(f"审稿：评分 {crit.get('score')}，问题 {len(crit.get('issues') or [])} 条"
                f"{'，要求补证 ' + str(len(crit.get('extra_queries') or [])) + ' 个检索词' if crit.get('extra_queries') else ''}")

            # 回环：审稿说要补证 → 再搜一轮补进证据池
            if crit.get("extra_queries"):
                for qy in crit["extra_queries"][:3]:
                    _gather(ws, 0, [qy], per_query=int(cfg.get("per_query") or 2), log=log)

            # ⑤ 修订：只重写被点到 high/mid 的节
            by_sec: Dict[int, List[Dict[str, Any]]] = {}
            for it in crit.get("issues") or []:
                if it.get("severity") in ("high", "mid") and 1 <= int(it.get("section") or 0) <= len(ws.outline):
                    by_sec.setdefault(int(it["section"]) - 1, []).append(it)
            for k, i in enumerate(sorted(by_sec)):
                _set(tid, stage_line=f"⑤ 修订：第{i + 1}节（{len(by_sec[i])} 条意见）",
                     progress=0.80 + 0.14 * k / max(1, len(by_sec)))
                try:
                    new = _rewrite_section(ws, i, by_sec[i], model)
                    if new and _cjk_len(new) >= 80:
                        ws.drafts[i] = new
                        ws.digests[i] = _digest(new)
                except Exception as exc:  # noqa: BLE001
                    log(f"第{i + 1}节修订失败（保留原稿）：{type(exc).__name__}")
        else:
            log("快研档：跳过审稿与修订")

        # ⑥ 成稿
        _set(tid, stage_line="⑥ 成稿：摘要 · 参考文献 · 方法与局限", progress=0.95)
        abstract = _abstract(ws, model)
        stats = {"queries": nq, "sources": len(ws.evidence), "ms": int((_now() - t0) * 1000)}
        doc = _assemble(ws, q, crit, abstract, stats=stats, revise=bool(cfg.get("revise")))
        RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
        path = RESEARCH_DIR / f"{tid}.md"
        path.write_text(doc, encoding="utf-8")
        meta = {"id": tid, "q": q, "depth": str(depth or "standard"), "title": ws.title,
                "thesis": ws.thesis, "score": crit.get("score"), "words": _cjk_len(doc),
                "sources": [e.ref() for e in ws.evidence], "ts": _now(), "ms": stats["ms"]}
        (RESEARCH_DIR / f"{tid}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        result = {"id": tid, "title": ws.title, "text": doc, "path": str(path), "words": meta["words"],
                  "score": crit.get("score"), "verdict": crit.get("verdict"), "sources": len(ws.evidence),
                  "ms": stats["ms"], "outline": [s.get("h") for s in ws.outline]}
        _set(tid, status="done", progress=1.0, stage_line="成稿完成", result=result, finished=_now())
        try:
            import laap_dive_chatlog as CL  # noqa: PLC0415
            CL.record_turn(q, f"【研究稿·{ws.title}】{_snip(abstract or ws.thesis or doc, 300)}",
                           source="research", session="dive")
            try:
                CL.research_record(tid, q, ws.title, str(depth or "standard"), meta["words"],
                                   crit.get("score"), str(path))
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass
        payload = {"type": "research_done", "id": tid, "title": ws.title, "path": str(path),
                   "words": meta["words"], "score": crit.get("score")}
        if emit:
            emit(payload)
        _emit(payload)
        return result
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        _set(tid, status="failed", error=err, finished=_now(), stage_line="没做成：" + err[:120])
        payload = {"type": "research_failed", "id": tid, "error": err}
        if emit:
            emit(payload)
        _emit(payload)
        raise


def start(question: str, depth: str = "standard", model: str = "") -> Dict[str, Any]:
    """后台起一篇研究（不阻塞调用方）。返回 {"ok":true,"id":...}。"""
    q = (question or "").strip()
    if not q:
        return {"ok": False, "error": "问题为空"}
    tid = "r-" + uuid.uuid4().hex[:8]
    _set(tid, id=tid, q=q, depth=str(depth or "standard"), status="running", started=_now(),
         progress=0.01, stage_line="接过去了…", log=[])

    def _work() -> None:
        try:
            run(q, depth, model, tid=tid)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_work, name="dive-research", daemon=True).start()
    return {"ok": True, "id": tid}


def status(tid: str) -> Dict[str, Any]:
    """给控制口用：精简的状态视图（成稿时带全文）。"""
    t = get(tid)
    if not t:
        return {"ok": False, "error": "没有这个研究任务"}
    out = {"ok": True, "id": t.get("id"), "status": t.get("status"), "q": t.get("q"),
           "depth": t.get("depth"), "title": t.get("title"), "progress": t.get("progress"),
           "stage": t.get("stage_line"), "log": t.get("log") or [], "outline": t.get("outline") or []}
    res = t.get("result") or {}
    if t.get("status") == "done":
        out.update({"text": res.get("text") or "", "path": res.get("path") or "",
                    "words": res.get("words"), "score": res.get("score"),
                    "verdict": res.get("verdict"), "sources": res.get("sources"), "ms": res.get("ms")})
    if t.get("status") == "failed":
        out["error"] = t.get("error")
    return out