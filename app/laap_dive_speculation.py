# -*- coding: utf-8 -*-
"""推测门（SpeculationGate）—— 借 pipecat `src/pipecat/turns/speculation_gate.py` 与 eager_end_of_turn。

pipecat 的做法：STT 常常在「用户还没说完」时就猜句尾（eager end-of-turn）。
猜测一旦发生，就先把回复算起来（speculate），但**按住**不发；
    确认（真说完了）→ 放行；
    撤回（他又说下去了）→ 整个丢掉，状态 DROPPING，不再吐一个字的旧回答。
状态只有三个：HOLDING（算起来了，按着）/ RELEASED（确认了，给）/ DROPPED（撤回了，扔）。

对 LAAP-dive 本地语音：VAD 等到 500ms 静音才断句、然后才去转写 + 调脑。
这套门让我们 250ms 静音时就开始转写+想回答，真静够 500ms 就把现成的给它；
中间他一开口，这次猜的就丢掉——他不会听到半句「我以为你说完了」。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Coroutine, Optional


class SpeculationGate:
    def __init__(self) -> None:
        self.state = "idle"          # idle | holding | released | dropped
        self.started_at = 0.0
        self.task: Optional[asyncio.Task] = None
        self.latency_s: Optional[float] = None
        self.stats = {"started": 0, "released": 0, "dropped": 0, "failed": 0}

    # -- 生命周期 ---------------------------------------------------------
    def begin(self, coro_factory: Callable[[], Coroutine[Any, Any, Any]]) -> bool:
        """开始猜（若已有一次在按着，先丢掉旧的——同一时刻只留一个）。"""
        if self.state == "holding":
            self.drop()
        try:
            self.task = asyncio.get_running_loop().create_task(coro_factory())
        except RuntimeError:
            # 没有事件循环（单测里可以直接用 begin_sync 路径）
            raise
        self.state = "holding"
        self.started_at = time.time()
        self.stats["started"] += 1
        return True

    @property
    def done(self) -> bool:
        return bool(self.task and self.task.done())

    def peek(self) -> Any:
        """如果猜的结果已经好了就拿到（不发、不 await）。"""
        if self.task and self.task.done() and not self.task.cancelled():
            exc = self.task.exception()
            if exc is None:
                return self.task.result()
        return None

    async def confirm(self, timeout: Optional[float] = None) -> Any:
        """确认说完 → 放行：给结果（或者等它算完）。"""
        if self.task is None:
            return None
        try:
            res = await asyncio.wait_for(asyncio.shield(self.task), timeout) if timeout else await self.task
        except Exception:  # noqa: BLE001 —— 超时/失败都算没猜到，调用方走原路
            self.stats["failed"] += 1
            self.state = "released"
            self.task = None
            return None
        self.latency_s = round(time.time() - self.started_at, 3)
        self.state = "released"
        self.stats["released"] += 1
        self.task = None
        return res

    def drop(self) -> None:
        """撤回：用户又说话了 / 超时 / 换人 —— 猜的全部作废。"""
        if self.task is not None:
            if not self.task.done():
                self.task.cancel()
            self.stats["dropped"] += 1
        self.task = None
        self.state = "dropped"

    def reset(self) -> None:
        self.drop()
        self.state = "idle"


if __name__ == "__main__":
    import json
    import sys

    async def demo():
        g = SpeculationGate()

        async def slow():
            await asyncio.sleep(0.15)
            return "算好的回答"

        g.begin(lambda: slow())
        assert g.state == "holding"
        await asyncio.sleep(0.02)
        g.drop()                      # 用户又说下去了 → 丢掉
        assert g.state == "dropped"
        r = await g.confirm()
        assert r is None
        g.begin(lambda: slow())
        r = await g.confirm()
        assert r == "算好的回答" and g.state == "released"
        print(json.dumps(g.stats))
        print("speculation gate demo OK")

    asyncio.run(demo()) if "--demo" in sys.argv else None
