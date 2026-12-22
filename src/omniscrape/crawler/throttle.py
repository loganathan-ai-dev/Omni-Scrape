"""Per-domain politeness: concurrency slots, fixed delays, robots Crawl-delay and AutoThrottle.

``DomainRateLimiter`` is a separate, optional cap on requests per minute per domain (a sliding 60-second window).

AutoThrottle follows Scrapy's published algorithm: target delay = latency / target_concurrency;
the next delay is the mean of the current delay and the target; non-2xx responses may raise the
delay but never lower it; the result is clamped to [download_delay, max_delay].
"""

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional
from urllib.parse import urlsplit

from omniscrape.exceptions import ConfigError


@dataclass
class _Slot:
    semaphore: asyncio.Semaphore
    delay: float
    last_request: float = float("-inf")
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class DomainThrottle:
    """``clock`` and ``sleep`` exist for tests."""

    def __init__(self, per_domain_concurrency: int = 8, download_delay: float = 0.0, autothrottle: bool = False,
                 start_delay: float = 1.0, max_delay: float = 60.0, target_concurrency: float = 1.0,
                 *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.clock = clock
        self.sleep = sleep
        self.per_domain_concurrency = per_domain_concurrency
        self.download_delay = download_delay
        self.autothrottle = autothrottle
        self.start_delay = start_delay
        self.max_delay = max_delay
        self.target_concurrency = max(0.01, target_concurrency)
        self._slots: dict[str, _Slot] = {}
        self._floors: dict[str, float] = {}
        self._paused_until: dict[str, float] = {}

    def pause(self, domain: str, seconds: float) -> None:
        """Pause all workers targeting ``domain`` for at least ``seconds`` (e.g. HTTP 429 Retry-After)."""
        if seconds <= 0:
            return
        until = self.clock() + min(float(seconds), 60.0)
        if until > self._paused_until.get(domain, 0.0):
            self._paused_until[domain] = until

    def set_floor(self, domain: str, delay: Optional[float]) -> None:
        """Minimum delay for a domain (e.g. robots.txt Crawl-delay)."""
        if delay:
            self._floors[domain] = max(self._floors.get(domain, 0.0), float(delay))
            slot = self._slots.get(domain)
            if slot:
                slot.delay = max(slot.delay, self._floors[domain])

    def _slot(self, domain: str) -> _Slot:
        if domain not in self._slots:
            initial = self.start_delay if self.autothrottle else self.download_delay
            self._slots[domain] = _Slot(asyncio.Semaphore(self.per_domain_concurrency),
                                        max(initial, self._floors.get(domain, 0.0)))
        return self._slots[domain]

    def wait_time(self, domain: str) -> Optional[float]:
        """Seconds until ``acquire(domain)`` would not have to wait (``0`` = now), or ``None`` while every concurrency slot
        of the domain is taken (only a ``release`` frees one). Takes nothing. A scheduler asks this first, so that it never
        waits for one domain while another is ready."""
        slot = self._slots.get(domain) or self._slot(domain)
        if slot.semaphore.locked():
            return None
        now = self.clock()
        wait = self._paused_until.get(domain, 0.0) - now
        if slot.delay > 0:
            wait = max(wait, slot.last_request + slot.delay - now)
            if slot.lock.locked():                     # another caller is waiting for this turn
                wait = max(wait, 0.01)
        return max(0.0, wait)

    async def acquire(self, domain: str) -> None:
        """Take a slot, waiting for a pause and the delay. Does not yield when ``wait_time(domain)`` is ``0``."""
        slot = self._slots.get(domain) or self._slot(domain)
        await slot.semaphore.acquire()
        paused_until = self._paused_until.get(domain, 0.0)
        if paused_until > 0:
            wait = paused_until - self.clock()
            if wait > 0:
                await self.sleep(wait)
        if slot.delay > 0:
            async with slot.lock:  # space out request *starts* on this domain
                wait = slot.last_request + slot.delay - self.clock()
                if wait > 0:
                    await self.sleep(wait)
                slot.last_request = self.clock()

    def release(self, domain: str, latency_s: Optional[float] = None, status: Optional[int] = None) -> None:
        slot = self._slots[domain]
        slot.semaphore.release()
        if self.autothrottle and latency_s is not None:
            target = latency_s / self.target_concurrency
            new = (slot.delay + target) / 2.0
            if status is not None and not 200 <= status < 300 and new < slot.delay:
                new = slot.delay  # errors never speed the crawl up
            floor = max(self.download_delay, self._floors.get(domain, 0.0))
            slot.delay = min(self.max_delay, max(floor, new))

    def delay_of(self, domain: str) -> float:
        return self._slot(domain).delay


def _hostname(domain: str) -> str:
    """The lower-case hostname of ``domain`` (a host, ``host:port`` or a URL); no port, userinfo, path or trailing dot."""
    text = domain.strip().lower()
    try:
        host = urlsplit(text if "//" in text else "//" + text).hostname
    except ValueError:
        host = None
    return (host or text).rstrip(".")


class DomainRateLimiter:
    """At most ``requests_per_minute`` request starts per hostname in any sliding 60-second window.

    ``await limiter.acquire(domain)`` returns once the request may start and records that moment; when the window is full it
    sleeps until the oldest start is 60 seconds old. Waiters of one domain are served first-in first-out (one lock per domain)
    and domains never delay each other. ``requests_per_minute=None`` (the default) turns the limiter into a no-op; otherwise it
    must be an integer >= 1 (``ConfigError``). The state is per instance, so per process: there is no cross-process limit.

    It only paces. It does not retry, rotate anything or look at responses. ``clock`` and ``sleep`` exist for tests.
    """

    WINDOW_S = 60.0
    PRUNE_EVERY = 256          # every this many ``acquire`` calls, idle domains are dropped

    def __init__(self, requests_per_minute: Optional[int] = None, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if requests_per_minute is not None and (
                isinstance(requests_per_minute, bool) or not isinstance(requests_per_minute, int) or requests_per_minute < 1):
            raise ConfigError(f"requests_per_minute must be an integer >= 1 (or None for no limit), got {requests_per_minute!r}")
        self.requests_per_minute = requests_per_minute
        self._clock = clock
        self._sleep = sleep
        self._starts: dict[str, deque[float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._acquires = 0

    def _prune(self) -> None:
        """Forget idle domains (nothing started in the last 60 s and nobody waiting) so the two dicts stay bounded by the
        domains active in a window, however many a long crawl visits. Runs synchronously, so no waiter is between ``get``
        and ``async with`` while it does."""
        now = self._clock()
        for key in list(self._locks):
            window, lock = self._starts[key], self._locks[key]
            while window and now - window[0] >= self.WINDOW_S:
                window.popleft()
            if not window and not lock.locked():
                del self._locks[key], self._starts[key]

    @property
    def enabled(self) -> bool:
        return self.requests_per_minute is not None

    def wait_time(self, domain: str) -> float:
        """Seconds until a request to ``domain`` could start without waiting (``0`` = now). Takes no permit."""
        limit = self.requests_per_minute
        if limit is None:
            return 0.0
        key = _hostname(domain)
        window = self._starts.get(key)
        if window is None:
            return 0.0
        now = self._clock()
        live = sum(1 for started in window if now - started < self.WINDOW_S)
        if live >= limit:
            return max(0.0, window[-limit] + self.WINDOW_S - now)
        return 0.05 if self._locks[key].locked() else 0.0      # someone is queued for the permit that just came free

    async def acquire(self, domain: str) -> None:
        limit = self.requests_per_minute
        if limit is None:
            return
        key = _hostname(domain)
        self._acquires += 1
        if self._acquires % self.PRUNE_EVERY == 0:
            self._prune()
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
            self._starts[key] = deque()
        window = self._starts[key]
        async with lock:                       # FIFO: asyncio.Lock wakes its waiters in arrival order
            while True:
                now = self._clock()
                while window and now - window[0] >= self.WINDOW_S:
                    window.popleft()
                if len(window) < limit:
                    break
                await self._sleep(window[0] + self.WINDOW_S - now)
            window.append(self._clock())
