"""Thread-safe proxy pool with rotation strategies, cool-down / trial health and optional per-proxy limits.

The pool also counts the data moved through each proxy (see ``fetchers.meter`` for what is and is not counted) and can stop
at a limit, for proxies paid per GB."""

import asyncio
import heapq
import itertools
import os
import random
import time
from collections import deque
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Callable, Optional, Union

from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.meter import ByteMeter, metering
from omniscrape.fetchers.proxy import ProxyURL, parse_proxy

STRATEGIES = ("round_robin", "random", "sticky", "latency")
_WINDOW = 20                 # recent outcomes per proxy, for the failure ratio
_SAMPLE = 8                  # "latency" weighs this many random candidates, so a pick stays cheap with thousands of proxies


class ProxyDataLimitError(ConfigError):
    """``ProxyPoolManager(max_bytes=...)`` is used up: nothing more is sent through the pool, and nothing goes out without a
    proxy in its place. Not retryable; a crawl stops and keeps the remaining pages pending."""


@dataclass
class _State:
    success: int = 0
    fail: int = 0
    recent: "deque[bool]" = field(default_factory=lambda: deque(maxlen=_WINDOW))
    level: int = 0           # exponent of the next cool-down
    resting: bool = False    # cooling down, or waiting for the result of its trial request
    trial: bool = False      # the one trial request is out
    until: float = 0.0       # end of the cool-down (of the trial's patience while one is out)
    latency: Optional[float] = None      # moving average, milliseconds
    inflight: int = 0
    waiters: list = field(default_factory=list)
    bytes: int = 0           # moved through this proxy, counted and estimated
    estimated: int = 0       # the estimated part of ``bytes``


class _Stats(dict):
    """What ``stats()`` returns: keyed by ``proxy_id``. ``[]`` also takes a proxy string that names exactly one entry
    (nothing of it is stored)."""

    def __missing__(self, key: str) -> Any:
        try:
            found: Optional[str] = parse_proxy(key).id
        except ConfigError:
            found = None
        if found is None or found not in self or f"{found}#2" in self:
            raise KeyError("no such proxy (or several on that host:port): stats() is keyed by proxy_id")
        return dict.__getitem__(self, found)


def read_proxy_file(path: Union[str, "os.PathLike[str]"]) -> list[tuple[int, str, ProxyURL]]:
    """``(line number, line as written, proxy)`` of every proxy in a text file: one per line, blank lines and lines
    starting with ``#`` skipped, a UTF-8 BOM accepted, duplicates dropped. ``ConfigError`` naming the line otherwise."""
    name = os.fspath(path)
    problem = ""
    text = ""
    try:
        with open(path, encoding="utf-8-sig") as handle:
            text = handle.read()
    except OSError as exc:
        problem = exc.strerror or type(exc).__name__
    except UnicodeDecodeError:          # the error object holds the whole file, passwords included: do not chain it
        problem = "it is not a UTF-8 text file"
    if problem:
        raise ConfigError(f"cannot read the proxy file {name}: {problem}")
    entries: list[tuple[int, str, ProxyURL]] = []
    seen: set[str] = set()
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        proxy = parse_proxy(line, line=number)
        if proxy not in seen:
            seen.add(proxy)
            entries.append((number, line, proxy))
    return entries


class ProxyPoolManager:
    """Pool of HTTP/SOCKS proxies (any format ``parse_proxy`` accepts).

    Strategies: ``round_robin`` (default), ``random``, ``sticky`` (one proxy per domain), ``latency`` (faster proxies are
    picked more often).

    Health: a proxy that fails (a network error or a 407, see ``record_result``) cools down for ``cooldown`` seconds,
    doubling each time it fails again, up to ``max_cooldown``. When the time is up it gets exactly ONE trial request; a
    success puts it back in rotation, a failure starts the next, longer cool-down. The backoff only starts over once the
    proxy's recent failure ratio is at most ``max_fail_ratio`` (judged after ``min_samples`` requests), so a flaky proxy
    rests longer and longer. When every proxy is resting, the one whose cool-down ends first is used anyway: a request is
    never sent without a proxy.

    ``max_per_proxy`` limits the requests in flight through one proxy (``OmniClient`` waits for a slot).

    ``max_bytes``: a limit on the data moved through the whole pool (all proxies together, this object only: nothing is
    saved). Once ``bytes_used`` reaches it, ``get_proxy`` and every new request through the pool raise
    ``ProxyDataLimitError``; the limit is passed by no more than the requests already under way. What is counted:
    ``fetchers.meter``. A custom fetcher that reports nothing is not limited.
    """

    def __init__(
        self,
        proxies: Optional[list[str]] = None,
        strategy: str = "round_robin",
        max_fail_ratio: float = 0.5,
        min_samples: int = 3,
        *,
        cooldown: float = 10.0,
        max_cooldown: float = 600.0,
        max_per_proxy: Optional[int] = None,
        max_bytes: Optional[int] = None,
        trial_timeout: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        if max_per_proxy is not None and max_per_proxy < 1:
            raise ConfigError(f"max_per_proxy must be at least 1, got {max_per_proxy!r}")
        if max_bytes is not None and (isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1):
            raise ConfigError(f"max_bytes must be an integer >= 1 (or None for no limit), got {max_bytes!r}")
        if cooldown < 0:
            raise ConfigError(f"cooldown must be 0 or more, got {cooldown!r}")
        self._lock = Lock()
        self.strategy = strategy
        self.max_fail_ratio = max_fail_ratio
        self.min_samples = min_samples
        self.cooldown = cooldown
        self.max_cooldown = max(cooldown, max_cooldown)
        self.max_per_proxy = max_per_proxy
        self.max_bytes = max_bytes
        self._bytes = 0               # through all proxies, removed ones included
        self.trial_timeout = trial_timeout
        self._clock = clock
        self._index = 0
        self._retry_index = 0         # retries for a proven proxy rotate on their own, so they do not skip anyone's turn
        self._domain_sticky: dict[str, str] = {}
        self._states: dict[str, _State] = {}
        self._ids: dict[str, str] = {}
        self._id_count: dict[str, int] = {}
        self._due: list[tuple[float, int, str]] = []          # (until, sequence, proxy) of resting proxies
        self._sequence = itertools.count()
        self.proxies: list[str] = []
        for number, proxy in enumerate(proxies or [], 1):
            self._add(parse_proxy(proxy, where=f"number {number} in the list"))

    @classmethod
    def from_file(cls, path: Union[str, "os.PathLike[str]"], **options: Any) -> "ProxyPoolManager":
        """A pool of the proxies in a text file (see ``read_proxy_file``). ``options`` go to the constructor. A file
        with no proxy is a ``ConfigError``: an empty pool would send requests from your own address."""
        entries = read_proxy_file(path)
        if not entries:
            raise ConfigError(f"no proxies in {os.fspath(path)}")
        return cls([proxy for _, _, proxy in entries], **options)

    # ------------------------------------------------------------------ membership
    def _add(self, proxy: ProxyURL) -> None:
        if proxy in self._states:
            return
        self.proxies.append(proxy)
        self._states[proxy] = _State()
        self._number(proxy)

    def add_proxy(self, proxy: str) -> None:
        parsed = parse_proxy(proxy)
        with self._lock:
            self._add(parsed)

    def remove_proxy(self, proxy: str) -> None:
        with self._lock:
            key = self._key(proxy)
            if key is None:
                return
            self.proxies.remove(key)
            _wake(self._states.pop(key))
            self._domain_sticky = {d: p for d, p in self._domain_sticky.items() if p != key}

    def _key(self, proxy: str) -> Optional[str]:
        """The pool's own spelling of ``proxy``, or ``None`` when it is not a member."""
        if proxy in self._states:
            return proxy
        try:
            parsed = parse_proxy(proxy)
        except ConfigError:
            return None
        return parsed if parsed in self._states else None

    def _number(self, proxy: str) -> str:
        found = self._ids.get(proxy)
        if found is None:
            base = parse_proxy(proxy).id
            count = self._id_count.get(base, 0) + 1
            self._id_count[base] = count
            found = self._ids[proxy] = base if count == 1 else f"{base}#{count}"
        return found

    def proxy_id(self, proxy: str) -> str:
        """The stable, credential-free id of a member, as ``stats()`` uses it: ``host:port``, or ``host:port#n`` when the
        pool holds several proxies on one ``host:port`` (numbered as they were added). Plain ``host:port`` for a stranger."""
        with self._lock:
            key = self._key(proxy)
            return self._number(key) if key is not None else parse_proxy(proxy).id

    # ------------------------------------------------------------------ selection
    def is_healthy(self, proxy: str) -> bool:
        """``False`` while the proxy is cooling down or waiting for its trial request."""
        with self._lock:
            key = self._key(proxy)
            return key is None or self._closed(key)

    def _closed(self, proxy: str) -> bool:
        state = self._states.get(proxy)
        return state is not None and not state.resting

    def _free(self, proxy: str) -> bool:
        state = self._states[proxy]
        return self.max_per_proxy is None or state.inflight < self.max_per_proxy

    def _rest(self, proxy: str, state: _State, until: float) -> None:
        state.until = until
        heapq.heappush(self._due, (until, next(self._sequence), proxy))

    def _start_trial(self, proxy: str, now: float) -> str:
        state = self._states[proxy]
        state.trial = True
        self._rest(proxy, state, now + self.trial_timeout)     # a trial that never reports becomes due again
        return proxy

    def _due_trial(self, now: float) -> Optional[str]:
        while self._due and self._due[0][0] <= now:
            until, _, proxy = heapq.heappop(self._due)
            state = self._states.get(proxy)
            if state is not None and state.resting and state.until == until:
                return self._start_trial(proxy, now)
        return None

    def _choose(self, accept: Callable[[str], bool]) -> Optional[str]:
        """One proxy that ``accept`` allows, by the strategy; ``None`` when there is none."""
        pool = self.proxies
        count = len(pool)
        if self.strategy in ("random", "sticky", "latency"):
            wanted = _SAMPLE if self.strategy == "latency" else 1
            # a few random draws first: the full scan is only needed when most of the pool is unusable
            picked = [p for p in (pool[random.randrange(count)] for _ in range(wanted * 4)) if accept(p)]
            picked = list(dict.fromkeys(picked))[:wanted]
            if not picked:
                usable = [p for p in pool if accept(p)]
                if not usable:
                    return None
                picked = random.sample(usable, min(wanted, len(usable)))
            if self.strategy != "latency":
                return picked[0]
            known = [s for p in picked if (s := self._states[p].latency) is not None]
            fastest = min(known, default=1.0)            # an unmeasured proxy counts as the fastest, so it gets measured
            weights = [1.0 / max(1.0, self._latency_of(p, fastest)) ** 2 for p in picked]
            return random.choices(picked, weights)[0]
        for step in range(count):                        # round robin: the next one in line that is allowed
            position = (self._index + step) % count
            if accept(pool[position]):
                self._index = position + 1
                return pool[position]
        return None

    def _latency_of(self, proxy: str, default: float) -> float:
        latency = self._states[proxy].latency
        return default if latency is None else latency

    def get_proxy(self, domain: Optional[str] = None, exclude: Optional[Collection[str]] = None) -> Optional[str]:
        """The next proxy. ``exclude`` lists proxies that just failed at the network level (see ``OmniClient``): they are
        skipped when any other proxy is available, a sticky domain moves to another one, and a proxy that has delivered
        before is preferred. ``ProxyDataLimitError`` once ``max_bytes`` is used up."""
        self.check_limit()
        with self._lock:
            if not self.proxies:
                return None
            now = self._clock()
            skip = set(exclude or ())
            sticky = self.strategy == "sticky" and bool(domain)
            if sticky:
                current = self._domain_sticky.get(domain or "")
                if current is not None and current not in skip and self._closed(current):
                    return current
            chosen = None if skip else self._due_trial(now)
            if chosen is None:
                chosen = self._pick(skip, now)
            if sticky:
                self._domain_sticky[domain or ""] = chosen
            return chosen

    def _pick(self, skip: set, now: float) -> str:
        filters: list[Callable[[str], bool]] = []
        if skip:                                  # a retry: a proxy known to work beats one nobody has tried
            turn, self._index = self._index, self._retry_index
            chosen = self._choose(lambda p: p not in skip and self._closed(p) and self._states[p].success > 0
                                  and self._free(p))
            self._retry_index, self._index = self._index, turn
            if chosen is not None:
                return chosen
        filters.append(lambda p: p not in skip and self._closed(p) and self._free(p))
        if self.max_per_proxy is not None:
            filters.append(lambda p: p not in skip and self._closed(p))
        if skip:
            filters.append(self._closed)          # an excluded proxy that is not resting beats a resting one
        for accept in filters:
            chosen = self._choose(accept)
            if chosen is not None:
                return chosen
        # Every usable proxy is resting: take the one that comes back first, as its trial.
        candidates = [p for p in self.proxies if p not in skip] or self.proxies
        idle = [p for p in candidates if not self._states[p].trial]
        if idle:
            return self._start_trial(min(idle, key=lambda p: self._states[p].until), now)
        self._index += 1
        return candidates[(self._index - 1) % len(candidates)]

    # ------------------------------------------------------------------ results
    def record_result(self, proxy: str, success: bool, latency_ms: Optional[float] = None) -> None:
        """Record whether the proxy itself worked: ``True`` once it delivered any HTTP response (a 403 or 429 included: that
        is the site's answer, not a proxy fault), ``False`` when it failed to connect or deliver (``OmniClient`` also counts a
        407, the proxy's own auth demand). Health decides which proxy a *new* fetch gets, never a reaction to a block."""
        with self._lock:
            key = self._key(proxy)
            if key is None:
                return
            state = self._states[key]
            state.recent.append(success)
            if success:
                state.success += 1
                state.resting = state.trial = False
                if latency_ms is not None:
                    state.latency = latency_ms if state.latency is None else 0.7 * state.latency + 0.3 * latency_ms
                samples = len(state.recent)
                if samples < self.min_samples or state.recent.count(False) / samples <= self.max_fail_ratio:
                    state.level = 0
                return
            state.fail += 1
            now = self._clock()
            if state.resting and not state.trial and now < state.until:
                return            # a request sent before the cool-down began: it must not double the wait again
            state.level = min(state.level + 1, 32)
            state.resting, state.trial = True, False
            self._rest(key, state, now + min(self.cooldown * 2 ** (state.level - 1), self.max_cooldown))

    def abandon(self, proxy: str) -> None:
        """The request given to ``proxy`` ended without telling anything about it (cancelled, a local error): if it was
        the trial, another one may be sent."""
        with self._lock:
            key = self._key(proxy)
            if key is None:
                return
            state = self._states[key]
            if state.resting and state.trial:
                state.trial = False
                self._rest(key, state, self._clock())

    # ------------------------------------------------------------------ per-proxy limit
    def is_saturated(self, proxy: str) -> bool:
        """``True`` when ``max_per_proxy`` requests are already in flight through ``proxy``."""
        with self._lock:
            key = self._key(proxy)
            return key is not None and not self._free(key)

    async def acquire(self, proxy: str) -> bool:
        """Wait for a free slot on ``proxy`` (returns at once without ``max_per_proxy``); pair with ``release``. ``True`` when
        it had to wait: the proxy's health may have changed meanwhile."""
        waited = False
        if self.max_per_proxy is None:
            return waited
        while True:
            with self._lock:
                key = self._key(proxy)
                if key is None:
                    return waited
                state = self._states[key]
                if state.inflight < self.max_per_proxy:
                    state.inflight += 1
                    return waited
                loop = asyncio.get_running_loop()
                waiter = (loop, loop.create_future())
                state.waiters.append(waiter)
            waited = True
            try:
                await waiter[1]
            finally:
                with self._lock:
                    if waiter in state.waiters:
                        state.waiters.remove(waiter)

    def release(self, proxy: str) -> None:
        if self.max_per_proxy is None:
            return
        with self._lock:
            key = self._key(proxy)
            if key is None:
                return
            state = self._states[key]
            state.inflight = max(0, state.inflight - 1)
            _wake(state)

    # ------------------------------------------------------------------ data used
    @property
    def bytes_used(self) -> int:
        """Bytes moved through the pool's proxies (counted and estimated)."""
        return self._bytes

    @property
    def limit_reached(self) -> bool:
        return self.max_bytes is not None and self._bytes >= self.max_bytes

    def check_limit(self) -> None:
        """``ProxyDataLimitError`` once ``max_bytes`` is used up."""
        if self.limit_reached:
            raise ProxyDataLimitError(
                f"proxy data limit reached: {self._bytes:,} of {self.max_bytes:,} bytes used through this pool; no further "
                "request is sent", details={"bytes_used": self._bytes, "max_bytes": self.max_bytes})

    def record_bytes(self, proxy: str, counted: int, estimated: int = 0) -> None:
        """Add data moved through ``proxy``: ``counted`` from transfer counters, ``estimated`` otherwise."""
        with self._lock:
            key = self._key(proxy)
            if key is None:
                return
            state = self._states[key]
            state.bytes += counted + estimated
            state.estimated += estimated
            self._bytes += counted + estimated

    @contextmanager
    def metered(self, proxy: str) -> Iterator[Optional[ByteMeter]]:
        """Around one request through ``proxy``: ``ProxyDataLimitError`` if the limit is used up, else what the fetcher
        transfers inside is added to the proxy, also when the request fails. Nothing for a proxy that is not a member."""
        with self._lock:
            member = self._key(proxy) is not None
        if not member:
            yield None
            return
        self.check_limit()
        with metering() as meter:
            try:
                yield meter
            finally:
                self.record_bytes(proxy, meter.counted, meter.estimated)

    # ------------------------------------------------------------------ reporting
    def stats(self) -> dict[str, dict[str, int]]:
        """``{proxy_id: {"success": n, "fail": n, "bytes": n, "estimated_bytes": n}}``; ``bytes`` is all the data counted for
        the proxy, ``estimated_bytes`` the part of it that is an estimate (browser and httpx requests). The keys never contain a
        credential (see ``proxy_id``)."""
        with self._lock:
            return _Stats({self._number(p): {"success": s.success, "fail": s.fail, "bytes": s.bytes, "estimated_bytes": s.estimated}
                           for p in self.proxies for s in (self._states[p],)})

    def __repr__(self) -> str:
        resting = sum(s.resting for s in list(self._states.values()))
        return f"ProxyPoolManager({len(self.proxies)} proxies, strategy={self.strategy!r}, resting={resting})"


def _wake(state: _State) -> None:
    """Wake every task waiting for a slot; each checks again (waking only one would lose the wake-up if it was cancelled)."""
    waiters, state.waiters = state.waiters, []
    for loop, future in waiters:
        try:
            loop.call_soon_threadsafe(_resolve, future)
        except RuntimeError:       # that event loop is closed
            pass


def _resolve(future: "asyncio.Future[None]") -> None:
    if not future.done():
        future.set_result(None)
