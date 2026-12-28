"""Per-host request spacing.

The limiter hands out time slots. Each host has a "next free slot"; a caller
reserves that slot, pushes the marker forward by the host's interval, and
sleeps until its slot arrives. Reserving is synchronous (no ``await`` between
reading and updating the marker), so concurrent coroutines always get distinct
slots, and one slow host never delays requests to another.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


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
        self._clock = clock
        self._sleep = sleep

    def interval(self, host: str) -> float:
        """Return the minimum gap in seconds between requests to ``host``."""
        return self._intervals.get(host, self._default_interval)

    def slow_down(self, host: str, min_interval: float) -> None:
        """Widen the gap for ``host`` (for example to honour a Crawl-delay).

        The interval can only grow: a robots.txt directive may make scrapekit
        slower than the recipe asks for, never faster.
        """
        if min_interval > self.interval(host):
            self._intervals[host] = min_interval

    def reserve(self, host: str) -> float:
        """Reserve the next slot for ``host`` and return how long to wait for it."""
        now = self._clock()
        slot = max(now, self._next_slot.get(host, now))
        self._next_slot[host] = slot + self.interval(host)
        return slot - now

    async def acquire(self, host: str) -> float:
        """Wait until a request to ``host`` is allowed; return the time waited."""
        delay = self.reserve(host)
        if delay > 0:
            await self._sleep(delay)
        return delay
