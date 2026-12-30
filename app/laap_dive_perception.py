"""V0.6.1 bounded perception and generation fence; one instance per authorized session.

All methods run on the owning asyncio loop. Drivers must enforce the generation
at the actual side-effect boundary; cancellation cannot undo completed actions.
"""
import asyncio
from dataclasses import dataclass
from time import monotonic

@dataclass(frozen=True)
class Sample:
    channel: str
    sequence: int
    generation: int
    received: float
    data: bytes

class Perception:
    LIMITS = {"audio": 640, "vision": 2 * 1024 * 1024}
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.generation = 0
        self.queues = {"audio": asyncio.Queue(12), "vision": asyncio.Queue(1)}
        self.sequence = {"audio": -1, "vision": -1}
        self.dropped = {"audio": 0, "vision": 0}
        self.closed = False

    def offer(self, channel, sequence, generation, data):
        if self.closed or generation != self.generation:
            return False
        if channel not in self.queues or type(sequence) is not int or sequence < 0:
            raise ValueError("invalid sample")
        if not isinstance(data, bytes) or not data or len(data) > self.LIMITS[channel]:
            raise ValueError("invalid payload")
        if channel == "audio" and len(data) != 640:
            raise ValueError("expected 20ms PCM16")
        if sequence <= self.sequence[channel]:
            return False
        self.sequence[channel] = sequence
        q = self.queues[channel]
        if q.full():
            q.get_nowait()
            self.dropped[channel] += 1
        q.put_nowait(Sample(channel, sequence, generation, self.clock(), data))
        return True

    async def take(self, channel, max_age=0.5):
        if max_age <= 0:
            raise ValueError("invalid age")
        q = self.queues[channel]
        while not self.closed:
            item = await q.get()
            if item is None:
                break
            if self.current(item.generation) and self.clock() - item.received <= max_age:
                return item
            self.dropped[channel] += 1
        raise EOFError("session closed")

    def current(self, generation):
        return not self.closed and generation == self.generation

    def interrupt(self):
        self.generation += 1
        for channel, q in self.queues.items():
            while not q.empty():
                q.get_nowait()
                self.dropped[channel] += 1
            self.sequence[channel] = -1
        return self.generation

    def close(self):
        if not self.closed:
            self.interrupt()
            self.closed = True
            # Contract: exactly one consumer per channel.
            for q in self.queues.values():
                q.put_nowait(None)
