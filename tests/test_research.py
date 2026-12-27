# -*- coding: utf-8 -*-
"""探索研究模式（laap_dive_research）：动态上下文 + 五段流程，离线（假模型 / 假检索）验证。

跑法：python tests/test_research.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
_tmp = tempfile.mkdtemp(prefix="dive-research-test-")
os.environ["LAAP_DIVE_STATE_DIR"] = _tmp
os.environ["LAAP_DIVE_SETTINGS"] = str(Path(_tmp) / "dive-settings.json")
os.environ["LAAP_DIVE_CHATLOG"] = str(Path(_tmp) / "chat-log.jsonl")
os.environ["LAAP_DIVE_RESEARCH_DIR"] = str(Path(_tmp) / "dive-research")

PLAN = {
    "title": "注意力机制如何影响长文本推理能力",
    "thesis": "长文本推理的瓶颈在于证据选取而非记忆容量本身。",
    "keywords": ["长上下文", "注意力", "证据选取"],
    "sections": [
        {"h": "问题界定", "goal": "界定长文本推理与上下文窗口的口径差异。", "queries": ["长上下文 推理 窗口 区别"]},
        {"h": "机理与实证", "goal": "看注意力的位置偏差与检索式选证的实证。", "queries": ["lost in the middle", "attention position bias"]},
        {"h": "反驳与边界", "goal": "给最强反方：容量本身也可能就是瓶颈。", "queries": ["long context capacity bottleneck"]},
    ],
}


def main() -> int:
    import laap_dive_research as R
    import laap_dive_tools as DT

    # ── 小件 ──
    hits = R._parse_search("1. 注意力机制的论文｜摘要内容｜https://a.example/x\n2. 没有链接的一条｜只有摘要")
    assert hits[0]["url"] == "https://a.example/x" and hits[1]["url"] == "", hits
    assert R._extract_json('好的：```json\n{"a":1}\n```') == {"a": 1}
    assert R._extract_json('前言 {"score": 8, "issues": []} 尾巴')["score"] == 8
    assert "注意" in R._terms("注意力机制如何影响") and "影响" in R._terms("注意力机制如何影响")
    ex = R._excerpt("无关内容" * 200 + "注意力机制在长文本中会衰减" + "其他" * 200, ["注意力", "长文本"], 120)
    assert "注意力" in ex, ex
    assert R._trim_lead("## 2. 某节标题\n正文一段").startswith("正文"), R._trim_lead("## 2. 某节标题\n正文一段")
    assert R._trim_lead("正文开头不剥").startswith("正文开头")

    # ── 动态上下文：相关性挑证据、预算封顶、前文只留要点 ──
    cfg = dict(R.DEPTHS["quick"])
    ws = R.WorkSet("注意力机制如何影响长文本推理能力", cfg)
    ws.outline = PLAN["sections"]
    ws.title = PLAN["title"]
    ws.thesis = PLAN["thesis"]
    ws.add_evidence("https://a.example/1", "lost in the middle: 位置偏差", "lost in the middle 研究表明上下文中间的证据被忽略 " * 5, 1, "lost in the middle")
    ws.add_evidence("https://a.example/2", "无关页面", "天气与股市的内容" * 40, 0, "长上下文 推理 窗口 区别")
    ws.add_evidence("https://a.example/3", "attention position bias", "attention position bias 实验 " * 5, 1, "attention position bias")
    pick = ws.pick(1)
    assert pick and pick[0].section == 1, [e.sid for e in pick]          # 本节证据排前
    small = ws.pick(1, budget=200)
    assert sum(len(e.text) for e in small) <= 200 + 700, sum(len(e.text) for e in small)
    ws.drafts[0] = "第1节正文"
    ws.digests[0] = "第1节要点：口径已界定。"
    ctx = ws.build_context(1)
    assert "✅已写" in ctx and "⬜待写" in ctx and "第1节要点" in ctx and "[S1]" in ctx.split("[本节可用证据]")[0] or "[S" in ctx
    assert ws.add_evidence("https://a.example/1", "重复", "x" * 100, 1, "q") is None   # 同 URL 去重

    # ── 全流程（假模型 / 假检索） ──
    calls = {"plan": 0, "write": 0, "critic": 0, "rewrite": 0, "abstract": 0}

    def fake_chat(messages, max_tokens=2000, temperature=0.45, model="", timeout=180.0):
        last = messages[-1]["content"]
        if "只输出一个 JSON 对象" in last and "立题" in last:
            calls["plan"] += 1
            body = json.dumps(PLAN, ensure_ascii=False)
        elif "匿名审稿" in last:
            calls["critic"] += 1
            body = json.dumps({"score": 7.5, "verdict": "立论清楚，但一节缺反方。",
                               "issues": [{"section": 1, "severity": "high", "problem": "无据断言过多",
                                           "fix": "补 [S] 编号并限定范围"},
                                          {"section": 3, "severity": "low", "problem": "措辞偏激", "fix": "收敛"}],
                               "extra_queries": ["long context capacity bottleneck 实证"]}, ensure_ascii=False)
        elif "重写这一节" in last:
            calls["rewrite"] += 1
            body = "修订后的第一节正文：口径已分清，关键事实均有引文 [S1]，并给出最强反方及其成立条件。" * 3
        elif "写一段 180-260 字的学术摘要" in last:
            calls["abstract"] += 1
            body = "本文区分上下文窗口与长文本推理两个口径，梳理位置偏差的实证，并讨论容量假说的反驳。"
        elif "只写第" in last:
            calls["write"] += 1
            n = int(last.split("只写第")[1].split("节")[0])
            body = f"第{n}节正文。事实性断言有据：长上下文检索存在位置偏差 [S1]。反方：容量假说成立的条件是任务需全局聚合。[S2]"
            if n == 1:
                body = "## 1. 问题界定\n" + body
        else:
            body = "（无关调用）"
        return {"text": body, "model": "fake", "usage": {}, "ms": 5}

    def fake_search(q):
        return (f"1. {q} 的相关论文｜摘要｜https://a.example/{abs(hash(q)) % 999}\n"
                f"2. {q} 的另一篇｜摘要｜https://b.example/{abs(hash(q)) % 999}")

    def fake_fetch(url, timeout=7.0, limit=6000):
        return ("针对该问题的研究显示：attention 存在位置偏差，长上下文中间段被忽略。" + "证据段落。" * 30)[:1200]

    R._chat = fake_chat            # type: ignore[assignment]
    DT.web_search = fake_search    # type: ignore[assignment]
    R._fetch_text = fake_fetch     # type: ignore[assignment]

    res = R.run("注意力机制如何影响长文本推理能力", depth="quick")
    assert res["title"] == PLAN["title"], res["title"]
    doc = res["text"]
    if not ("# 注意力机制如何影响长文本推理能力" in doc and "## 摘要" in doc and "## 1. 问题界定" in doc):
        print("DEBUG DOC:\n" + doc[:1200])
    assert "# 注意力机制如何影响长文本推理能力" in doc and "## 摘要" in doc and "## 1. 问题界定" in doc
    assert "## 方法与局限" in doc and "参考文献" in doc
    assert "[S1]" in doc and "https://" in doc
    assert Path(res["path"]).exists() and Path(res["path"]).read_text(encoding="utf-8") == doc
    assert calls["write"] == 3 and calls["plan"] == 1 and calls["abstract"] == 1
    # quick 档不审稿
    assert calls["critic"] == 0 and calls["rewrite"] == 0

    # ── standard 档：走审稿 + 补证 + 定向修订 ──
    calls.update({"plan": 0, "write": 0, "critic": 0, "rewrite": 0, "abstract": 0})
    res2 = R.run("注意力机制如何影响长文本推理能力", depth="standard")
    assert calls["critic"] == 1, calls
    assert calls["rewrite"] >= 1, calls          # 第1节（high）被重写
    doc2 = res2["text"]
    assert "修订后的第一节正文" in doc2, "修订稿没进成稿"
    assert "审稿评分" in doc2 and "总评" in doc2

    # ── start()：后台线程 + 状态可查 ──
    t0 = R.start("测试后台研究", depth="quick")
    assert t0["ok"] and t0["id"]
    for _ in range(80):
        st = R.status(t0["id"])
        if st.get("status") in ("done", "failed"):
            break
        time.sleep(0.1)
    st = R.status(t0["id"])
    assert st["status"] == "done", st
    assert st["text"].startswith("# ") and st["words"] > 0
    assert any("立题" in (l.get("line") or "") for l in st["log"])

    # ── 假模型全挂：要 failed，不编稿 ──
    def dead_chat(*a, **k):
        raise RuntimeError("HTTP 402 余额不足")

    R._chat = dead_chat  # type: ignore[assignment]
    try:
        R.run("会失败的研究", depth="quick")
        raise AssertionError("应当抛错")
    except RuntimeError:
        pass
    print("test_research OK；成稿字数：", res["words"], " / standard:", res2["words"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
