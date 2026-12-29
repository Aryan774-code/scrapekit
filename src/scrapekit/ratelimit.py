"""Per-host request spacing.

The limiter hands out time slots. Each host has a "next free slot"; a caller
reserves that slot, pushes the marker forward by the host's interval, and
sleeps until its slot arrives. Reserving is synchronous (no ``await`` between
reading and updating the marker), so concurrent coroutines always get distinct
slots, and one slow host never delays requests to another.

:meth:`HostRateLimiter.turn` combines a slot with a concurrency limit. The slot
is taken when the request is really about to start: a slot reserved earlier
could pass while the caller still waits for a free connection, and a queue of
such callers would then be released in a burst.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager


class HostRateLimiter:
    """Spaces requests to the same host at least ``1 / rate`` seconds apart."""

    def __init__(
        self,
        rate: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self._default_interval = 1.0 / rate
        self._intervals: dict[str, float] = {}
        self._next_slot: dict[str, float] = {}
        self._last_slot: dict[str, float] = {}  # the slot handed out most recently
        self._queues: dict[str, asyncio.Lock] = {}
        self._clock = clock
        self._sleep = sleep

    def interval(self, host: str) -> float:
        """Return the minimum gap in seconds between requests to ``host``."""
        return self._intervals.get(host, self._default_interval)

    def slow_down(self, host: str, min_interval: float) -> None:
        """Widen the gap for ``host`` (for example to honour a Crawl-delay).

        The interval can only grow: a robots.txt directive may make scrapekit
        slower than the recipe asks for, never faster. The slot after the
        one handed out last moves as well: the request that fetched
        robots.txt was spaced by the old interval, and the first page must
        not follow it sooner than the delay robots.txt has just asked for.
        """
        if min_interval > self.interval(host):
            self._intervals[host] = min_interval
            last = self._last_slot.get(host)
            if last is not None and last + min_interval > self._next_slot.get(host, float("-inf")):
                self._next_slot[host] = last + min_interval

    def reserve(self, host: str) -> float:
        """Reserve the next slot for ``host`` and return how long to wait for it."""
        now = self._clock()
        slot = max(now, self._next_slot.get(host, now))
        self._last_slot[host] = slot
        self._next_slot[host] = slot + self.interval(host)
        return slot - now

    async def acquire(self, host: str) -> float:
        """Wait until a request to ``host`` is allowed; return the time waited."""
        delay = self.reserve(host)
        if delay > 0:
            await self._sleep(delay)
        return delay

    def pause(self, host: str, seconds: float) -> None:
        """Hold back every request to ``host`` that has not started yet for ``seconds``."""
        until = self._clock() + seconds
        if until > self._next_slot.get(host, float("-inf")):
            self._next_slot[host] = until

    @asynccontextmanager
    async def turn(self, host: str, gate: asyncio.Semaphore) -> AsyncIterator[None]:
        """Run one request to ``host`` while holding ``gate``.

        Callers for the same host queue up in order. Nobody holds the gate while
        waiting for a slot, so a slow host does not use up the concurrency limit.
        """
        async with self._queues.setdefault(host, asyncio.Lock()):
            while True:
                slot = self._next_slot.get(host, float("-inf"))
                delay = slot - self._clock()
                if delay > 0:
                    await self._sleep(delay)
                await gate.acquire()
                if self._next_slot.get(host, float("-inf")) <= slot:
                    break
                gate.release()  # the host was paused in the meantime: wait again
            self.reserve(host)
        try:
            yield
        finally:
            gate.release()
