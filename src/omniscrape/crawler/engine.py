"""Asynchronous crawl engine.

Every request goes through ``OmniClient`` (retries, circuit breaker, proxy pool, tier escalation).
On top of that the engine adds: robots.txt (on by default) with Crawl-delay, a priority queue
with fingerprint dedup and optional SQLite persistence (pause/resume), per-domain concurrency and
AutoThrottle, scope limits (domains, depth, page budget), item pipelines and streaming.

Scheduling: a worker takes the highest-priority request (first in, first out among equals) whose site is ready *now*, so a
site that is delayed, paused, at its concurrency limit, out of its ``requests_per_minute`` or still loading robots.txt never
makes a worker wait while another site has work. The last free worker goes to a site that has nothing in flight, if one has
work of at least the same priority (or waits up to ``_HOLD_S`` for such a site's next turn), so one slow site cannot take
every worker.

Rendering: with ``tier=None`` (the default) a page is fetched over HTTP, and in a browser when it turns out to be a
client-rendered shell (``max_browser_pages`` limits how many). A URL pattern with three shells and no page that was fine over
HTTP goes to the browser directly. A failed render never loses a page: the HTTP response is used, with a warning.

Blocks are never crawled through: a page that is a recognised challenge, CAPTCHA or access-denied page (``detected_block``)
is counted in ``CrawlStats.blocked``, pauses its domain for ``block_pause_s`` and, when it was served with a 2xx status, is not
parsed, counted as a page or followed (``on_blocked`` is told instead). Nothing is retried or escalated to get past it.
"""

import asyncio
import heapq
import inspect
import time
from collections import Counter
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional, Union
from urllib.parse import urljoin, urlsplit

from omniscrape.classifier.strategies import EscalationStrategy, detected_block
from omniscrape.crawler.queue import RequestQueue, site_of
from omniscrape.crawler.robots import RobotsCache, RobotsRules
from omniscrape.crawler.spider import Request, Spider
from omniscrape.crawler.throttle import DomainRateLimiter, DomainThrottle
from omniscrape.crawler.urls import canonicalize, fingerprint, origin
from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.registry import tier_of
from omniscrape.models import FetchResult
from omniscrape.observability.logging import get_logger
from omniscrape.parsers.selector import Selector
from omniscrape.storage.base import BaseStorage

logger = get_logger("omniscrape.crawler.engine")

Pipeline = Callable[[Any], Any]  # returns the (possibly changed) item, or None to drop it
_DONE = object()
CANCEL_GRACE_S = 5.0        # on cancellation, how long pages already being parsed may take to finish
STORAGE_FAILURE_LIMIT = 5   # pages in a row with a failed storage write that end the crawl
_LEARN_AFTER = 3            # shells of one URL pattern (and no page fine over HTTP) before the HTTP attempt is skipped
_RECHECK_EVERY = 10         # every n-th such page is still tried over HTTP, to notice that the pattern is not all shells
_HOLD_S = 5.0               # how long the last free worker waits for the turn of a site that has nothing in flight


class _Abort(Exception):
    """Ends the crawl; ``run`` raises ``cause``."""

    def __init__(self, cause: BaseException):
        super().__init__(str(cause))
        self.cause = cause


@dataclass
class CrawlStats:
    started: float = field(default_factory=time.time)
    finished: Optional[float] = None
    pages: int = 0
    items: int = 0
    failed: int = 0
    dropped_items: int = 0
    robots_blocked: int = 0
    filtered_offsite: int = 0
    filtered_depth: int = 0
    filtered_budget: int = 0
    duplicates: int = 0
    invalid_requests: int = 0   # yielded Requests that could not be scheduled (e.g. unknown session name)
    blocked: int = 0            # fetched pages that are a recognised challenge / CAPTCHA / access block (any status)
    browser_pages: int = 0      # responses rendered by a browser tier
    storage_errors: int = 0     # items the storage backend failed to write
    already_finished: bool = False   # resume found nothing left to do
    status_counts: Counter = field(default_factory=Counter)

    @property
    def elapsed(self) -> float:
        return (self.finished or time.time()) - self.started

    @property
    def pages_per_sec(self) -> float:
        return self.pages / self.elapsed if self.elapsed else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"pages": self.pages, "items": self.items, "failed": self.failed, "dropped_items": self.dropped_items,
                "robots_blocked": self.robots_blocked, "filtered_offsite": self.filtered_offsite,
                "filtered_depth": self.filtered_depth, "filtered_budget": self.filtered_budget,
                "duplicates": self.duplicates, "invalid_requests": self.invalid_requests, "blocked": self.blocked,
                "browser_pages": self.browser_pages, "storage_errors": self.storage_errors,
                "already_finished": self.already_finished, "status_counts": dict(self.status_counts),
                "elapsed_s": round(self.elapsed, 3), "pages_per_sec": round(self.pages_per_sec, 2)}


def _host_port(url: str) -> tuple[str, Optional[int]]:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    try:
        host = host.encode("idna").decode()
    except UnicodeError:
        pass
    return host, parts.port


def _url_pattern(url: str) -> str:
    """Pages built from one template: same host, same depth, ids and the last path segment generalised, same query keys."""
    parts = urlsplit(url)
    segments = [s for s in parts.path.split("/") if s]
    if segments:
        segments = ["*" if any(c.isdigit() for c in s) else s for s in segments[:-1]] + ["*"]
    keys = sorted({pair.partition("=")[0] for pair in parts.query.split("&") if pair})
    return f"{parts.netloc.lower()}/{'/'.join(segments)}?{','.join(keys)}"


class CrawlEngine:
    def __init__(
        self,
        spider: Spider,
        storage: Optional[BaseStorage] = None,
        use_checkpoint: bool = False,
        *,
        client: Optional[Any] = None,
        obey_robots: bool = True,
        max_pages: Optional[int] = None,
        max_depth: Optional[int] = None,
        allowed_domains: Optional[list[str]] = None,
        concurrency: Optional[int] = None,
        per_domain_concurrency: Optional[int] = None,
        download_delay: float = 0.0,
        autothrottle: bool = False,
        queue_path: Optional[str] = None,
        resume: bool = True,
        tier: Optional[Union[int, str]] = None,
        user_agent: str = "omniscrape",
        pipelines: Optional[list[Pipeline]] = None,
        retries: int = 2,
        start_from_sitemap: bool = False,
        block_pause_s: float = 30.0,
        on_blocked: Optional[Callable[[Request, FetchResult], Any]] = None,
        requests_per_minute: Optional[int] = None,
        max_browser_pages: Optional[int] = None,
        retry_failed: bool = False,
    ):
        """``tier``: ``None`` (default) fetches over HTTP and renders client-rendered pages in a browser; ``1`` is HTTP only;
        ``2`` / ``3`` / a fetcher name use that fetcher for every page. A request or session tier wins. Requests with a body
        (or a method other than GET) are never sent to a browser.

        ``max_browser_pages``: at most this many pages per run are rendered automatically (``0`` disables rendering, ``None``
        = no limit). Requests that name a browser tier are not counted. A missing browser never fails the crawl.

        ``max_pages``: at most this many requests are fetched per run (a resumed crawl gets the budget again).

        ``resume``: with a queue file that holds requests, continue it; when nothing is pending, do nothing
        (``stats.already_finished``). ``False`` forgets the file and starts again. ``retry_failed``: queue the failed pages
        again (not the blocked ones).

        ``block_pause_s``: seconds a domain is paused after one of its pages was a recognised block (a challenge, CAPTCHA or
        access-denied page; not a plain 429 / 503, whose ``Retry-After`` pause is unchanged). ``0`` disables it; it must be
        between 0 and 60 (the throttle never pauses longer), else ``ConfigError``. The longer of this and a ``Retry-After`` wins.

        ``on_blocked(request, result)``: called for a recognised block served with a 2xx status, instead of the spider's
        callback. Sync, async or async-generator, and its output (items, requests) is handled like a spider callback's. Such a
        page is not counted as a page, parsed or followed. A block served with another status (a bare 403, a 503 challenge) is
        only counted, paused and marked failed: ``on_blocked`` is not called for it.

        ``requests_per_minute``: passed to the ``OmniClient`` the engine creates (see ``OmniClient``); an injected ``client`` is
        configured by the caller, so the value is not applied to it (no double limiting)."""
        if isinstance(block_pause_s, bool) or not isinstance(block_pause_s, (int, float)) or not 0 <= block_pause_s <= 60:
            raise ConfigError(f"block_pause_s must be between 0 and 60 seconds (0 disables it), got {block_pause_s!r}")
        if max_browser_pages is not None and (isinstance(max_browser_pages, bool) or not isinstance(max_browser_pages, int)
                                              or max_browser_pages < 0):
            raise ConfigError(f"max_browser_pages must be an integer >= 0 (or None for no limit), got {max_browser_pages!r}")
        DomainRateLimiter(requests_per_minute)           # validates it now (ConfigError), not when the crawl starts
        self.block_pause_s = float(block_pause_s)
        self.on_blocked = on_blocked
        self.requests_per_minute = requests_per_minute
        self.spider = spider
        self.storage = storage
        self.client = client
        self._owns_client = client is None
        self.obey_robots = obey_robots
        self.max_pages = max_pages
        self.max_depth = max_depth if max_depth is not None else getattr(spider, "max_depth", None)
        self.allowed_domains = list(allowed_domains if allowed_domains is not None else getattr(spider, "allowed_domains", []) or [])
        self._allowed_domains_norm = [d.lower().lstrip(".") for d in self.allowed_domains if d]
        self.concurrency = max(1, concurrency or getattr(spider, "concurrency", 10))
        self.throttle = DomainThrottle(per_domain_concurrency or self.concurrency, download_delay, autothrottle)
        if use_checkpoint and not queue_path:
            folder = Path.home() / ".omniscrape" / "queues"
            folder.mkdir(parents=True, exist_ok=True)
            queue_path = str(folder / f"{spider.name}.db")
        self.queue_path = queue_path
        self.resume = resume
        self.retry_failed = retry_failed
        self.tier = tier
        self.max_browser_pages = max_browser_pages
        self.user_agent = user_agent
        self.pipelines = list(pipelines or [])
        self.retries = retries
        self.start_from_sitemap = start_from_sitemap
        self.stats = CrawlStats()
        self._cond: Optional[asyncio.Condition] = None
        self._item_queue: Optional[asyncio.Queue] = None
        self._ran = False
        self._reset_run_state()

    def _reset_run_state(self) -> None:
        self._scheduled = 0
        self._started_fetches = 0
        self._waiting_workers = 0
        self._in_flight = 0
        self._stop = False
        self._active: Counter = Counter()                  # site -> requests in flight
        self._timers: list[tuple[float, str]] = []         # (throttle clock, site) of sites waiting for their turn
        self._parked: set[str] = set()                     # sites at their concurrency limit
        self._rules: dict[str, RobotsRules] = {}           # origin -> robots.txt rules
        self._preps: dict[str, asyncio.Task] = {}          # origin -> robots.txt / sitemap task
        self._prep_sites: dict[str, set[str]] = {}         # origin -> sites held until that task ends
        self._prep_wait: dict[str, None] = {}              # sites held until a task slot is free, oldest first
        self._seeding: Counter = Counter()                 # site -> sitemap seeding tasks running
        self._unseeded = 0                                 # sitemap seeding tasks that have not completed
        self._alarm: Optional[asyncio.Task] = None
        self._alarm_at = 0.0
        self._emitting: set[asyncio.Task] = set()          # workers that are handling a fetched page
        self._fatal: Optional[BaseException] = None
        self._storage_failures = 0                         # pages in a row with an item that could not be stored
        self._storage_error: Optional[BaseException] = None
        self._browser_used = 0
        self._browser_missing: Optional[str] = None
        self._shells: Counter = Counter()                  # URL pattern -> pages that needed rendering
        self._direct: Counter = Counter()                  # URL pattern -> pages due to skip the HTTP attempt
        self._fine_patterns: set[str] = set()              # URL patterns with a page that was fine over HTTP

    # ------------------------------------------------------------------ public
    async def run(self) -> CrawlStats:
        from omniscrape.client import OmniClient

        self._check_session(self.spider.default_session)  # fail fast on a typo, before any request is sent
        if not self._owns_client and self.requests_per_minute is not None:
            logger.warning("requests_per_minute is ignored for an injected client: configure OmniClient(requests_per_minute=...)")
        if self.client is None or (self._owns_client and self._ran):
            self.client = OmniClient(retries=self.retries, retry_delay=0.1, requests_per_minute=self.requests_per_minute)
        self._ran = True
        self._reset_run_state()
        self._cond = asyncio.Condition()
        self.stats = CrawlStats()
        queue: Optional[RequestQueue] = None
        try:
            queue = self.queue = RequestQueue(self.queue_path)
            self.robots = RobotsCache(self.client, self.user_agent) if self.obey_robots else None
            if await self._prepare_queue():
                logger.info(f"Crawl '{self.spider.name}' started (concurrency={self.concurrency}, robots={self.obey_robots})")
                await self._run_workers()
        finally:
            cleanup_error = await self._close_all(queue)
        if cleanup_error is not None:
            raise cleanup_error
        logger.info(f"Crawl '{self.spider.name}' finished: {self.stats.to_dict()}")
        return self.stats

    async def stream(self) -> AsyncIterator[Any]:
        """Run the crawl and yield items as they are scraped.

        If the crawl fails before it starts (e.g. an unknown ``default_session``), the error is raised here
        instead of leaving the consumer waiting forever. Closing the generator (``aclose()``, or leaving a ``async with
        contextlib.aclosing(engine.stream())`` block early) cancels the crawl.
        """
        items: asyncio.Queue = asyncio.Queue()
        self._item_queue = items
        task = asyncio.create_task(self.run())
        getter: Optional[asyncio.Future] = None
        try:
            while True:
                getter = asyncio.ensure_future(items.get())
                await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    item = getter.result()
                    if item is _DONE:
                        break
                    yield item
                    continue
                # run() finished without signalling completion: it failed before the crawl started.
                task.result()
                break
            await task
        finally:
            if getter is not None and not getter.done():
                getter.cancel()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self._item_queue = None

    def _session_options(self, req: Request) -> tuple[Any, Optional[dict[str, str]], dict[str, Any]]:
        """``(tier, headers, extra fetch kwargs)`` for a request, from its session and its own overrides."""
        name = req.session or self.spider.default_session
        opts = dict((self.spider.sessions or {}).get(name, {})) if name else {}
        session_tier = opts.pop("tier", None)
        tier = req.tier if req.tier is not None else (session_tier if session_tier is not None else self.tier)
        headers = {**(opts.pop("headers", None) or {}), **(req.headers or {})}
        if req.method.upper() != "GET" or req.data is not None or req.json is not None:
            # a browser tier would navigate with GET and drop the body: use HTTP unless the request insists
            if tier is None:
                tier = 1
            elif tier_of(tier) in (2, 3):
                if req.tier is not None or session_tier is not None:
                    raise ConfigError(f"{req.method} {req.url}: browser tiers only send GET without a body")
                tier = 1
        for key in ("data", "json"):
            value = getattr(req, key)
            if value is not None:
                opts[key] = value
        return tier, headers or None, opts

    def _check_session(self, name: Optional[str]) -> None:
        if name and name not in (self.spider.sessions or {}):
            known = ", ".join(sorted(self.spider.sessions or {})) or "none defined"
            raise ConfigError(f"Unknown session {name!r} on spider {self.spider.name!r} (sessions: {known})")

    def _in_scope(self, url: str) -> bool:
        if not self._allowed_domains_norm:
            return True
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        netloc = parts.netloc.lower()
        return any(host == d or host.endswith("." + d) or netloc == d or (d.startswith("www.") and host == d[4:])
                   for d in self._allowed_domains_norm)

    async def schedule(self, req: Request) -> bool:
        self._check_session(req.session)
        if req.method != "GET" or req.data is not None or req.json is not None:
            self._session_options(req)      # a body on a browser tier is refused now, not at fetch time
        if urlsplit(req.url).scheme not in ("http", "https"):
            return False
        if not self._in_scope(req.url):
            self.stats.filtered_offsite += 1
            return False
        if self.max_depth is not None and req.depth > self.max_depth:
            self.stats.filtered_depth += 1
            return False
        rules = self._rules.get(origin(req.url))
        if rules is not None and not rules.allowed(self.user_agent, req.url):
            # known to be disallowed: record it without taking a place in the page budget
            if self.queue.record(req, "failed" if rules.disallow_all else "done"):
                self.stats.robots_blocked += 1
            else:
                self.stats.duplicates += 1
            return False
        # Without persistence, stop collecting links once the budget is reached (saves memory). A link whose origin's
        # robots.txt is not loaded yet may still turn out disallowed, so it neither counts nor is dropped.
        # With a persistent queue, keep every link as pending so a budget stop is a resumable pause;
        # the budget then limits fetches in _worker only.
        counts = self.robots is None or rules is not None
        if counts and self.max_pages is not None and self.queue_path is None and self._scheduled >= self.max_pages:
            self.stats.filtered_budget += 1
            return False
        if not self.queue.add(req):
            self.stats.duplicates += 1
            return False
        self._scheduled += counts
        await self._wake()
        return True

    # ------------------------------------------------------------------ start / resume
    async def _prepare_queue(self) -> bool:
        """Fill the queue (fresh start) or continue the stored one; ``False`` when there is nothing to do."""
        queue = self.queue
        if self.resume and any(queue.counts().values()):
            if self.retry_failed and (again := queue.retry_failed()):
                logger.info(f"Retrying {again} failed requests of '{self.spider.name}'")
            unseeded = queue.get_meta("seeded") == "0"          # interrupted while collecting the start requests
            self._scheduled = len(queue)
            if unseeded:
                await self._seed(resuming=True)
            elif not queue.has_unfinished():                    # finished: only start URLs it has never seen are new
                if not await self._seed(resuming=True, only_new=True):
                    self.stats.already_finished = True
                    states = ", ".join(f"{n} {state}" for state, n in sorted(queue.counts().items()))
                    logger.warning(f"Crawl '{self.spider.name}' in {self.queue_path} is already finished ({states}) and "
                                   "there is no new start URL; nothing to do. Pass resume=False to start again, or "
                                   "retry_failed=True to retry failed pages.")
                    return False
            logger.info(f"Resuming '{self.spider.name}' with {len(queue)} pending requests")
            return True
        queue.reset()
        await self._seed(resuming=False)
        return True

    async def _seed(self, *, resuming: bool, only_new: bool = False) -> int:
        """Schedule the start requests (when ``resuming``, those not seen before) and start the sitemap seeding; returns how
        many were scheduled. ``only_new`` leaves the sitemaps of already seen start URLs alone."""
        if not only_new:
            self.queue.set_meta("seeded", "0")
        start_reqs: list[Request] = []
        added = 0
        async for req in self.spider.start_requests():
            if resuming and self.queue.has_seen(req.fingerprint()):
                if not only_new:
                    start_reqs.append(req)
                continue
            start_reqs.append(req)
            added += await self.schedule(req)
        if only_new:
            if not added:
                return 0
            self.queue.set_meta("seeded", "0")
        if not (self.start_from_sitemap and start_reqs):
            self.queue.set_meta("seeded", "1")
            return added
        seen: set[str] = set()
        for req in start_reqs:
            base = origin(req.url)
            if base not in seen:
                seen.add(base)
                self._seeding[site_of(req.url)] += 1
                self._unseeded += 1
                self._prep_sites[base] = {site_of(req.url)}
                self._preps[base] = asyncio.create_task(self._prepare(base, req.url, seed=True))
        return added

    async def _prepare(self, base: str, url: str, *, seed: bool = False) -> None:
        """Load robots.txt for an origin (and seed its sitemaps) while the workers serve other sites."""
        try:
            rules: Optional[RobotsRules] = None
            if self.robots is not None:
                rules = self._rules[base] = await self.robots.rules_for(url)
            if seed:
                await self._seed_from_sitemaps(base, rules)
                self._unseeded -= 1
                if not self._unseeded:
                    self.queue.set_meta("seeded", "1")
        except Exception as exc:
            self._fatal = exc
        finally:
            self._preps.pop(base, None)
            if seed:
                self._seeding[site_of(url)] -= 1
            for site in self._prep_sites.pop(base, set()) | self._parked:
                self.queue.unhold(site)
            self._parked.clear()
            # only as many as can start a task now (all of them if nothing else will ever finish), not every waiting site
            free = self._prep_limit() - len(self._preps) if self._preps else len(self._prep_wait)
            for site in list(islice(self._prep_wait, max(0, free))):
                del self._prep_wait[site]
                self.queue.unhold(site)
            await self._wake()

    def _prep_limit(self) -> int:
        return max(16, 2 * self.concurrency)

    async def _seed_from_sitemaps(self, base: str, rules: Optional[RobotsRules]) -> None:
        from omniscrape.crawler.sitemap import sitemap_entries

        sitemaps = rules.sitemaps() if rules is not None else []
        if rules is not None and (delay := rules.crawl_delay(self.user_agent)):
            self.throttle.set_floor(site_of(base), delay)
        for sm in sitemaps or [f"{base}/sitemap.xml"]:
            limit = self.max_pages or 50_000
            for entry in await sitemap_entries(self.client, urljoin(base + "/", sm), limit, throttle=self.throttle,
                                               accept=self._accept_from_sitemap):
                meta = {"sitemap_lastmod": entry.lastmod} if entry.lastmod else None
                await self.schedule(Request(url=entry.url, meta=meta))

    def _accept_from_sitemap(self, url: str) -> bool:
        """Scope check of a sitemap URL, before it counts against the sitemap limit."""
        try:
            parts = urlsplit(url)
            _ = parts.port                              # a malformed port only fails when it is read
            if parts.scheme not in ("http", "https"):
                return False
            if self._in_scope(url):
                return True
        except ValueError as exc:
            logger.debug(f"sitemap URL skipped: {url}: {exc}")
            return False
        self.stats.filtered_offsite += 1
        return False

    # ------------------------------------------------------------------ scheduling
    async def _wake(self) -> None:
        if self._waiting_workers > 0 and self._cond is not None:
            async with self._cond:
                self._cond.notify_all()

    async def _ring(self, delay: float) -> None:
        await self.throttle.sleep(delay)
        self._alarm_at = float("inf")          # spent: the next _arm_alarm starts a new one
        await self._wake()

    def _arm_alarm(self) -> None:
        """Wake the waiting workers when the first delayed site becomes ready."""
        if not self._timers:
            return
        due = self._timers[0][0]
        if self._alarm is not None and not self._alarm.done():
            if self._alarm_at <= due:
                return
            self._alarm.cancel()
        self._alarm_at = due
        self._alarm = asyncio.create_task(self._ring(max(0.001, due - self.throttle.clock())))

    def _limiter_wait(self, url: str) -> float:
        limiter: Optional[DomainRateLimiter] = getattr(self.client, "_rate_limiter", None)
        return limiter.wait_time(site_of(url)) if limiter is not None and limiter.enabled else 0.0

    def _ready_now(self, site: str, req: Request) -> bool:
        """Whether the head request of ``site`` may start now. If not, the site is held (or the request dropped)."""
        queue = self.queue
        if self._seeding[site]:                  # released when its seeding task ends
            queue.hold(site)
            return False
        if self.robots is not None:
            base = origin(req.url)
            rules = self._rules.get(base)
            if rules is None:
                if base in self._preps:
                    self._prep_sites[base].add(site)
                elif len(self._preps) < self._prep_limit():
                    self._prep_sites[base] = {site}
                    self._preps[base] = asyncio.create_task(self._prepare(base, req.url))
                else:
                    self._prep_wait[site] = None
                queue.hold(site)
                return False
            if not rules.allowed(self.user_agent, req.url):
                popped = queue.pop_site(site)
                assert popped is not None
                self.stats.robots_blocked += 1
                if rules.disallow_all:          # robots.txt was unreachable or failing: worth a retry_failed later
                    queue.mark_failed(popped[0])
                else:
                    queue.mark_done(popped[0])
                return False
            if delay := rules.crawl_delay(self.user_agent):
                self.throttle.set_floor(site, delay)
        wait = self.throttle.wait_time(site)
        if wait is None:
            queue.hold(site)
            self._parked.add(site)
            return False
        wait = max(wait, self._limiter_wait(req.url))
        if wait > 0:
            queue.hold(site)
            heapq.heappush(self._timers, (self.throttle.clock() + wait, site))
            return False
        return True

    def _idle_site(self, priority: int) -> Optional[str]:
        """A ready site with nothing in flight whose best request has at least ``priority``."""
        queue = self.queue
        passed: list[str] = []
        found = None
        while (head := queue.next_site()) is not None:
            site, req = head
            if req.priority < priority:
                break
            if self._active[site]:
                queue.hold(site)
                passed.append(site)
            elif self._ready_now(site, req):
                found = site
                break
        for site in passed:
            queue.unhold(site)
        return found

    def _idle_turn_soon(self, priority: int) -> bool:
        """Whether a site with nothing in flight, whose next request has at least ``priority``, gets its turn within
        ``_HOLD_S``."""
        limit = self.throttle.clock() + _HOLD_S
        for due, site in self._timers:
            if due <= limit and not self._active[site]:
                req = self.queue.head(site)
                if req is not None and req.priority >= priority:
                    return True
        return False

    async def _select(self) -> Optional[tuple[str, str, Request]]:
        """Take ``(site, key, request)`` with its throttle slot, or ``None`` if no site is ready."""
        now = self.throttle.clock()
        while self._timers and self._timers[0][0] <= now:
            self.queue.unhold(heapq.heappop(self._timers)[1])
        while (head := self.queue.next_site()) is not None:
            site, req = head
            if not self._ready_now(site, req):
                continue
            if self.concurrency - self._in_flight <= 1 and self._active[site]:
                idle = self._idle_site(req.priority)
                if idle is None and self._idle_turn_soon(req.priority):
                    return None                       # the alarm wakes this worker when that turn comes
                site = idle or site
            popped = self.queue.pop_site(site)
            assert popped is not None
            # does not yield (the site is ready), so no other worker can take the same turn
            await self.throttle.acquire(site)
            self._active[site] += 1
            return site, popped[0], popped[1]
        return None

    # ------------------------------------------------------------------ workers
    async def _run_workers(self) -> None:
        workers = [asyncio.create_task(self._worker()) for _ in range(self.concurrency)]
        try:
            done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_EXCEPTION)
            for worker in done:
                worker.result()
        except _Abort as abort:
            await self._stop_workers(workers)
            raise abort.cause
        except BaseException:
            await self._stop_workers(workers)
            raise

    async def _stop_workers(self, workers: list[asyncio.Task]) -> None:
        """Cancel waiting and fetching workers (their requests stay pending); let those handling a page finish it, so that
        a resumed crawl neither loses nor repeats it."""
        self._stop = True
        for worker in workers:
            if worker not in self._emitting:
                worker.cancel()
        try:
            await asyncio.wait(workers, timeout=CANCEL_GRACE_S)
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def _close_all(self, queue: Optional[RequestQueue]) -> Optional[BaseException]:
        """Close everything, each step on its own; returns the first error."""
        self.stats.finished = time.time()
        tasks = [*self._preps.values(), *([self._alarm] if self._alarm is not None else [])]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        steps: list[tuple[str, Callable[[], Any]]] = []
        if queue is not None:
            steps.append(("queue", queue.close))
        if self._owns_client and self.client is not None:
            steps.append(("client", self.client.close))
        if self.storage:
            steps.append(("storage", self.storage.close))
        first: Optional[BaseException] = None
        for name, close in steps:
            try:
                outcome = close()
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception as exc:
                logger.error(f"Closing the {name} failed: {exc}")
                first = first or exc
        if self._item_queue is not None:
            await self._item_queue.put(_DONE)
        return first

    async def _worker(self) -> None:
        assert self._cond is not None
        task = asyncio.current_task()
        while True:
            async with self._cond:
                while True:
                    if self._fatal is not None:
                        raise _Abort(self._fatal)
                    if self._stop:
                        return
                    budget_left = self.max_pages is None or self._started_fetches < self.max_pages
                    picked = await self._select() if budget_left else None
                    if picked:
                        self._in_flight += 1
                        self._started_fetches += 1
                        break
                    if self._in_flight == 0 and not +self._seeding and (
                            not budget_left or (not len(self.queue) and not self._preps)):
                        self._stop = True
                        self._cond.notify_all()
                        return
                    self._arm_alarm()
                    self._waiting_workers += 1
                    try:
                        await self._cond.wait()
                    finally:
                        self._waiting_workers -= 1
            site, key, req = picked
            try:
                await self._process(site, key, req)
            except _Abort:
                raise
            except Exception as exc:  # never let one page kill a worker
                logger.error(f"Unhandled error processing {req.url}: {exc}")
                self.stats.failed += 1
                self.queue.mark_failed(key)
            finally:
                self._emitting.discard(task)
                async with self._cond:
                    self._in_flight -= 1
                    self._cond.notify_all()

    # ------------------------------------------------------------------ fetching
    def _can_render(self) -> bool:
        return self._browser_missing is None and (self.max_browser_pages is None or self._browser_used < self.max_browser_pages)

    async def _fetch(self, req: Request, tier: Any, headers: Optional[dict[str, str]], extra: dict[str, Any]) -> FetchResult:
        """One fetch. With ``tier=None`` the engine takes the client's HTTP-to-browser escalation apart, so that it can count
        browser pages against the budget and go straight to the browser for URL patterns that are all shells."""
        client: Any = self.client
        url, method = req.url, req.method
        if tier is not None:
            return await client.fetch(url, tier=tier, headers=headers, method=method, **extra)
        pattern = _url_pattern(url)
        if pattern not in self._fine_patterns and self._shells[pattern] >= _LEARN_AFTER and self._can_render():
            self._direct[pattern] += 1
            if self._direct[pattern] % _RECHECK_EVERY:
                rendered, problem = await self._render(
                    url, lambda: client.fetch(url, tier=2, headers=headers, method=method, **extra))
                if rendered is not None:
                    return rendered
                result: FetchResult = await client.fetch(url, tier=1, headers=headers, method=method, **extra)
                if self._is_fine(result):
                    self._fine_patterns.add(pattern)
                return self._unrendered(result, problem)
        result = await client.fetch(url, tier=1, headers=headers, method=method, **extra)
        if not (200 <= result.status_code < 300 and result.fetcher_tier == 1 and not detected_block(result)
                and self._can_render()):
            return result
        if EscalationStrategy.next_tier(result) != 2:
            self._fine_patterns.add(pattern)
            return result
        self._shells[pattern] += 1

        def escalate() -> Any:
            refetch = getattr(client, "_refetch_rendered", None)    # keeps the cookies and proxy, no second request permit
            if refetch is not None:
                return refetch(url, result, {**extra, "headers": headers})
            return client.fetch(url, tier=2, headers=headers, method=method, **extra)

        rendered, problem = await self._render(url, escalate)
        return rendered if rendered is not None else self._unrendered(result, problem)

    async def _render(self, url: str, fetch: Callable[[], Any]) -> tuple[Optional[FetchResult], str]:
        """An automatic browser fetch: ``(result, "")``, or ``(None, why)`` if it gave nothing better than HTTP would (an
        error, or a failure status that is not a block). A blocked render is a result: the site's answer is reported."""
        from omniscrape.client import _browser_unavailable

        self._browser_used += 1
        try:
            result: FetchResult = await fetch()
        except Exception as exc:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise asyncio.CancelledError() from exc
            if _browser_unavailable(exc):
                self._no_browser(exc)
                return None, "no browser is available"
            logger.warning(f"Rendering {url} failed: {type(exc).__name__}")
            return None, f"rendering failed ({type(exc).__name__})"
        if 200 <= result.status_code < 300 or detected_block(result):
            return result, ""
        if result.status_code in (429, 503):               # the site asked to slow down, whatever is returned
            from omniscrape.client import _header_value, _retry_after_seconds

            self.throttle.pause(site_of(url), _retry_after_seconds(_header_value(result.headers, "retry-after")) or 0.0)
        logger.warning(f"Rendering {url} returned HTTP {result.status_code}")
        return None, f"rendering returned HTTP {result.status_code}"

    def _is_fine(self, result: FetchResult) -> bool:
        return (200 <= result.status_code < 300 and result.fetcher_tier == 1 and not detected_block(result)
                and EscalationStrategy.next_tier(result) != 2)

    @staticmethod
    def _unrendered(result: FetchResult, why: str) -> FetchResult:
        return result.model_copy(update={"warnings": [*result.warnings, f"{result.url} was not rendered: {why}"]})

    def _no_browser(self, exc: BaseException) -> None:
        self._browser_used -= 1
        if self._browser_missing is None:
            self._browser_missing = type(exc).__name__
            logger.warning('No browser is available, client-rendered pages stay unrendered. Install it with: pip install '
                           '"omni-scraper[browser]" && playwright install chromium')

    async def _process(self, site: str, key: str, req: Request) -> None:
        """Fetch one request (whose throttle slot ``_select`` took) and handle the response."""
        started = time.perf_counter() if self.throttle.autothrottle else 0.0
        status: Optional[int] = None
        latency_s: Optional[float] = None
        blocked = False
        try:
            tier, headers, extra = self._session_options(req)
            result: FetchResult = await self._fetch(req, tier, headers, extra)
            status = result.status_code
            limiter = getattr(self.client, "_rate_limiter", None)
            if result.latency_ms > 0 or getattr(limiter, "enabled", False):
                latency_s = max(result.latency_ms, 0.0) / 1000.0     # the fetch itself, without any wait for a request permit
            blocked = detected_block(result)
        except Exception as exc:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise asyncio.CancelledError() from exc       # not a failed page: it stays pending
            self.stats.failed += 1
            self.queue.mark_failed(key)
            await self.spider.on_error(req, exc)
            return
        finally:
            # AutoThrottle adapts to the server's latency: the fetch's own (``result.latency_ms``), not the wall time, which
            # would include the ``requests_per_minute`` wait and make the delay chase our own limiter. A failed fetch has no
            # latency, and neither has a custom fetcher that reports none (when no request limit is set its wall time stands).
            elapsed_s = latency_s if latency_s is not None else ((time.perf_counter() - started) if started else None)
            pause = 0.0
            if status in (429, 503):
                from omniscrape.client import _header_value, _retry_after_seconds

                pause = _retry_after_seconds(_header_value(result.headers, "retry-after")) or 0.0
            if blocked and self.block_pause_s > 0:
                pause = max(pause, self.block_pause_s)       # the longer wait wins; ``pause`` caps it at 60 s
            if pause:
                self.throttle.pause(site, pause)
            self.throttle.release(site, elapsed_s, status)
            self._active[site] -= 1
            self._parked.discard(site)
            self.queue.unhold(site)                          # its readiness changed: look again
            if self.queue.has_site(site):
                await self._wake()

        self.stats.status_counts[result.status_code] += 1
        if result.fetcher_tier in (2, 3):
            self.stats.browser_pages += 1
        if blocked:
            self.stats.blocked += 1
        if not 200 <= result.status_code < 300:
            self.stats.failed += 1
            if blocked:
                self.queue.mark_blocked(key)                 # never retried, not even by retry_failed
            else:
                self.queue.mark_failed(key)
            return
        result.meta = dict(req.meta)
        if blocked:
            # A challenge or access-denied page served with a 2xx status: not a page, never parsed, no links followed.
            if self.on_blocked is not None:
                self._mark_emitting()
                if not await self._emit(self.on_blocked(req, result), req, result):
                    self._storage_failed(key)
                    return
            self.queue.mark_done(key)
            return

        requested = canonicalize(req.url)
        final = canonicalize(result.url) if result.url else requested
        redirected = final != requested
        if redirected:
            # The redirect target has to pass the same checks as a link: scope and robots.txt.
            if _host_port(result.url) != _host_port(req.url) and not self._in_scope(result.url):
                self.stats.filtered_offsite += 1
                if not req.depth:                   # or the crawl would end with no pages and no hint why
                    logger.warning(f"Start URL {req.url} redirects to {result.url}, outside allowed_domains: not parsed")
                self.queue.mark_done(key)
                return
            if self.robots is not None and not (await self.robots.rules_for(result.url)).allowed(self.user_agent, result.url):
                self.stats.robots_blocked += 1
                self.queue.mark_done(key)
                return

        selector = Selector(result.html, url=result.url)
        name = req._callback_key()
        get = req.method.upper() == "GET"
        if name is not None and get and not req.dont_filter and (final, name) in self.queue.visited:
            self.stats.duplicates += 1
            self.queue.mark_done(key)
            return
        # claimed before parsing, so that a concurrent duplicate is not parsed as well
        claimed = name is not None and get and (final, name) not in self.queue.visited
        if claimed:
            self.queue.visited.add((final, name))            # type: ignore[arg-type]
        self.stats.pages += 1

        callback = req.callback
        if callback is None and req.callback_name:
            callback = getattr(self.spider, req.callback_name, None)
        callback = callback or self.spider.parse
        self._mark_emitting()
        ok = False
        try:
            ok = await self._emit(callback(result, selector), req, result)
        finally:
            if not ok and claimed:                           # this page was not handled: let another route to it try
                self.queue.visited.discard((final, name))
        if not ok:
            self._storage_failed(key)
            return
        if claimed:
            self.queue.mark_done(key, final=final, callback=name)
        else:
            self.queue.mark_done(key)
        if redirected and claimed:
            self._settle_redirect(req, result.url, name)         # type: ignore[arg-type]

    def _storage_failed(self, key: str) -> None:
        """A page with an item that could not be stored. Pages are counted, not items, so that one page of bad items does
        not end the crawl; ``STORAGE_FAILURE_LIMIT`` such pages without any successful write in between do."""
        self.stats.failed += 1
        self.queue.mark_failed(key)
        self._storage_failures += 1
        if self._storage_failures >= STORAGE_FAILURE_LIMIT:
            logger.error(f"Storing failed on {self._storage_failures} pages in a row: stopping the crawl")
            assert self._storage_error is not None
            raise _Abort(self._storage_error)

    def _settle_redirect(self, req: Request, url: str, name: str) -> None:
        """The redirect target is handled: do not fetch it again, and drop an equivalent request still waiting for it."""
        target = fingerprint(url)
        self.queue.mark_seen(target)
        other = self.queue.pending(target)
        if other is not None and not other.dont_filter and (other._callback_key(), other.session, other.tier) == (
                name, req.session, req.tier):
            self.queue.drop(target)
            self._scheduled -= 1

    def _mark_emitting(self) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._emitting.add(task)

    async def _emit(self, output: Any, req: Request, result: FetchResult) -> bool:
        """Handle what a spider callback (or ``on_blocked``) produced: an async generator, an awaitable or an iterable.
        ``False`` if an item could not be stored."""
        ok = True
        if inspect.isasyncgen(output):
            async for out in output:
                ok = await self._handle_output(out, req, result) and ok
        elif inspect.isawaitable(output):
            for out in (await output) or []:
                ok = await self._handle_output(out, req, result) and ok
        else:
            for out in output or []:
                ok = await self._handle_output(out, req, result) and ok
        return ok

    async def _handle_output(self, out: Any, parent: Request, response: FetchResult) -> bool:
        if out is None:
            return True
        if isinstance(out, Request):
            try:
                if not out.url.startswith(("http://", "https://")):
                    out.url = urljoin(response.url, out.url)
                if not out._depth_given and not out.depth:
                    out.depth, out._depth_given = parent.depth + 1, True
                await self.schedule(out)
            except (ConfigError, ValueError, TypeError) as exc:       # TypeError: meta that cannot be saved
                # A bad request (e.g. a misspelt session name) skips that request only; the rest of the
                # callback's items and links are still processed.
                self.stats.invalid_requests += 1
                logger.error(f"Skipping request {out.url} from {response.url}: {exc}")
            return True
        item = out
        for pipe in self.pipelines:
            item = pipe(item)
            if inspect.isawaitable(item):
                item = await item
            if item is None:
                self.stats.dropped_items += 1
                return True
        stored = True
        if self.storage:
            try:
                await self.storage.write(item)
            except Exception as exc:
                stored = False
                self.stats.storage_errors += 1
                self._storage_error = exc
                logger.error(f"Storing an item from {response.url} failed: {exc}")
            else:
                self._storage_failures = 0
        if stored:
            self.stats.items += 1
        if self._item_queue is not None:
            await self._item_queue.put(item)
        return stored
