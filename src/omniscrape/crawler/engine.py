"""Asynchronous crawl engine.

Every request goes through ``OmniClient`` (retries, circuit breaker, proxy pool, tier escalation).
On top of that the engine adds: robots.txt (on by default) with Crawl-delay, a priority queue
with fingerprint dedup and optional SQLite persistence (pause/resume), per-domain concurrency and
AutoThrottle, scope limits (domains, depth, page budget), item pipelines and streaming.

Focused crawls (``focus=``): links are scored (see ``omniscrape.crawler.scoring``) and, among requests of equal
``Request.priority``, the best scored is taken first; without a focus the order is priority, then first found.

Scheduling: a worker takes the highest-priority request (highest focus score among equals, then first in, first out) whose site is ready *now*, so a
site that is delayed, paused, at its concurrency limit, out of its ``requests_per_minute`` or still loading robots.txt never
makes a worker wait while another site has work. The last free worker goes to a site that has nothing in flight, if one has
work of at least the same priority (or waits up to ``_HOLD_S`` for such a site's next turn), so one slow site cannot take
every worker.

Rendering: with ``tier=None`` (the default) a page is fetched over HTTP, and in a browser when it turns out to be a
client-rendered shell (``max_browser_pages`` limits how many). A URL pattern with three shells and no page that was fine over
HTTP goes to the browser directly. A failed render never loses a page: the HTTP response is used, with a warning.

Two things are reported and nothing is done about them (``page_checks``): a page whose text and images are those of an
earlier URL (``stats.repeated_pages``), and a "page not found" page served with a 2xx status (``stats.soft_404_pages``).
Each such response also says so in ``response.warnings``; it is parsed, counted and followed like any other.

Blocks are never crawled through: a page that is a recognised challenge, CAPTCHA or access-denied page (``detected_block``)
is counted in ``CrawlStats.blocked``, pauses its domain for ``block_pause_s`` and, when it was served with a 2xx status, is not
parsed, counted as a page or followed (``on_blocked`` is told instead). Nothing is retried or escalated to get past it.
"""

import asyncio
import hashlib
import heapq
import inspect
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from itertools import count, islice
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Optional, Protocol, Union
from urllib.parse import urljoin, urlsplit

import lxml.etree

from omniscrape.classifier.strategies import EscalationStrategy, detected_block
from omniscrape.crawler.queue import RequestQueue, site_of
from omniscrape.crawler.robots import RobotsCache, RobotsRules
from omniscrape.crawler.scoring import Focus, make_scorer, page_matches, score_link
from omniscrape.crawler.spider import Request, Spider
from omniscrape.crawler.throttle import DomainRateLimiter, DomainThrottle
from omniscrape.crawler.urls import canonicalize, fingerprint, origin
from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.pool import ProxyDataLimitError
from omniscrape.fetchers.registry import tier_of
from omniscrape.models import FetchResult
from omniscrape.observability.logging import get_logger
from omniscrape.parsers.selector import Selector
from omniscrape.storage.base import BaseStorage

logger = get_logger("omniscrape.crawler.engine")

Pipeline = Callable[[Any], Any]  # returns the (possibly changed) item, or None to drop it
CANCEL_GRACE_S = 5.0        # on cancellation, how long pages already being parsed may take to finish
STORAGE_FAILURE_LIMIT = 5   # pages in a row with a failed storage write that end the crawl
_LEARN_AFTER = 3            # shells of one URL pattern (and no page fine over HTTP) before the HTTP attempt is skipped
_RECHECK_EVERY = 10         # every n-th such page is still tried over HTTP, to notice that the pattern is not all shells
REPEATED_WARNING = "repeated content"           # the start of the ``response.warnings`` entry of such a page
NOT_FOUND_WARNING = "not found page"
_REPEAT_MIN_TEXT = 200      # characters of visible text below which two pages are not compared (empty shells, stubs)
_REPEAT_MEMORY = 100_000    # distinct pages remembered per run
_NOT_FOUND_MAX_TEXT = 1500  # a real "not found" page says little besides; an article about error 404 says much more
_NOT_FOUND_MAX_PAGE = 20_000
# no predicate here: with one, libxml2 takes quadratic time on large pages (80 ms instead of 5 ms at 350 KB)
_BODY_TEXT = lxml.etree.XPath("//body//text()", smart_strings=False)
_UNSEEN = ("script", "style", "noscript", "template")
_PICTURES = ("img", "source", "iframe")      # elements whose addresses are part of what a page shows
_OWN_TEXT = lxml.etree.XPath(
    "//body//text()[not(parent::script or parent::style or parent::noscript or parent::template or ancestor::nav "
    "or ancestor::header or ancestor::footer or ancestor::aside)]", smart_strings=False)
_TITLE_PARTS = re.compile(r"\s*(?:[|\u00b7\u2022\u00bb\u00ab]|::|\s[-\u2013\u2014/:]\s)\s*")
_LOOKED_FOR = r"(?: you(?: are|'re| were)? (?:looking for|requested))?"
_CANNOT = r"(?:can ?not|can't|could not|couldn't)"
# A title part or first heading that is nothing but one of these says "there is no such page"
_NOT_FOUND_TEXT = re.compile(
    r"(?:(?:oops|sorry|whoops)[!,.]? )?(?:(?:(?:http )?error )?404(?: error)?[ :.\-\u2013\u2014]*)?(?:"
    r"(?:the |this |that )?(?:web ?)?page" + _LOOKED_FOR + r" (?:(?:" + _CANNOT + r"|was not|wasn't|is not|isn't) (?:be )?found"
    r"|not found|does not exist|doesn't exist|no longer exists)"
    r"|we " + _CANNOT + r" find (?:the|that|this) page" + _LOOKED_FOR +
    r"|seite nicht gefunden|p\u00e1gina no encontrada|page (?:introuvable|non trouv\u00e9e)|pagina non trovata"
    r"|p\u00e1gina n\u00e3o encontrada|pagina niet gevonden|\u0441\u0442\u0440\u0430\u043d\u0438\u0446\u0430 "
    r"\u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430|\u30da\u30fc\u30b8\u304c\u898b\u3064\u304b"
    r"\u308a\u307e\u305b\u3093|\u9875\u9762(?:\u4e0d\u5b58\u5728|\u672a\u627e\u5230))"
    r"|(?:(?:http )?error 404|404 error|404 (?:page )?not found|not found[ :.\-\u2013\u2014]*(?:error )?\(?404\)?)")
_NOT_FOUND_HINT = {"404", "not found", "error", "oops"}     # enough only when the title and the heading both say so
_HOLD_S = 5.0               # how long the last free worker waits for the turn of a site that has nothing in flight


class _Abort(Exception):
    """Ends the crawl; ``run`` raises ``cause``."""

    def __init__(self, cause: BaseException):
        super().__init__(str(cause))
        self.cause = cause


# an answer to one of these belongs to one visitor (or is a part of a page): never cached
_PERSONAL_HEADERS = {"cookie", "authorization", "proxy-authorization", "range"}
_PERSONAL_OPTIONS = ("cookies", "session_cookies", "state_cookies", "auth")
_PERSONAL_FETCHERS = ("storage_state", "user_data_dir", "cdp_url", "cookies", "auth")      # a browser that is logged in
_RUNS = count(os.getpid())


def _data_limit_reached(client: Any) -> bool:
    return bool(getattr(getattr(client, "proxy_pool", None), "limit_reached", False))


def _retry_after(result: FetchResult) -> float:
    """The seconds its ``Retry-After`` header asks to wait, else 0."""
    from omniscrape.client import _header_value, _retry_after_seconds

    return _retry_after_seconds(_header_value(result.headers, "retry-after")) or 0.0


class _Robots(RobotsCache):
    """``RobotsCache`` takes any failure for "unreachable: crawl nothing"; a used-up proxy data limit is not that."""

    async def _fetch(self, base: str) -> RobotsRules:
        rules = await super()._fetch(base)
        if rules.disallow_all and _data_limit_reached(self.client):
            self.client.proxy_pool.check_limit()            # raises: nothing is remembered, the pages stay pending
        return rules


class ResponseCache(Protocol):
    """What ``CrawlEngine(cache=...)`` needs. Asked only for a GET without a body, a ``Range``, cookies, an ``Authorization``
    header or a saved login: such answers belong to one visitor. Once the client has sent a form (which may have logged it
    in) it is not asked again. A login by opening a link cannot be recognised: do not use a cache for such a crawl."""

    async def fetch(self, request: Request, download: Callable[..., Awaitable[FetchResult]], *, tier: Any,
                    variant: str) -> FetchResult:
        """The answer for ``request``: a remembered one, or ``await download(extra_headers)``. Safe to call concurrently.

        ``tier`` is the tier in force (``None``: automatic) and ``variant`` stands for the request headers and fetch options
        in force (``""``: none). A remembered answer may only be used for the same URL, tier and variant.

        ``extra_headers`` (optional, e.g. ``If-None-Match``) are sent over HTTP only, never by a browser; the result may then be a
        304. A 304 says nothing about a page a browser rendered (stored ``fetcher_tier`` 2 or 3): send none for those.

        An answer that is not a fresh download is a copy of its own with ``_cache_state`` ``"hit"`` (the site was not asked;
        ``latency_ms`` 0) or ``"unchanged"`` (the site said 304). Remember only 2xx pages that are not a recognised block, and
        never a download whose ``_cache_state`` is ``"personal"``: the client may have been logged in while it waited. An
        exception fails the page."""
        ...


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
    cached: int = 0             # pages answered by ``cache`` without asking the site
    unchanged: int = 0          # pages the site confirmed as unchanged since the cached copy (HTTP 304)
    matches: int = 0            # parsed pages that match ``focus``
    repeated_pages: int = 0     # parsed pages showing the same text and images as an earlier URL
    soft_404_pages: int = 0     # parsed pages that say "not found" although served with a 2xx status
    already_finished: bool = False   # resume found nothing left to do
    data_limit_reached: bool = False   # stopped by ``ProxyPoolManager(max_bytes=...)``; the rest is still pending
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
                "cached": self.cached, "unchanged": self.unchanged, "matches": self.matches,
                "repeated_pages": self.repeated_pages, "soft_404_pages": self.soft_404_pages,
                "already_finished": self.already_finished,
                "data_limit_reached": self.data_limit_reached, "status_counts": dict(self.status_counts),
                "elapsed_s": round(self.elapsed, 3), "pages_per_sec": round(self.pages_per_sec, 2)}


def _host_port(url: str) -> tuple[str, Optional[int]]:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    try:
        host = host.encode("idna").decode()
    except UnicodeError:
        pass
    return host, parts.port


def _said(text: str) -> str:
    """A title part or heading in the form it is compared in."""
    return " ".join(text.split()).replace("\u2019", "'").casefold().strip(" .!")


def _visible_text(root: Any) -> str:
    """The text of the body without scripts and styles, white space collapsed."""
    unseen = {element.text for element in root.iter(*_UNSEEN)}
    return " ".join("".join([text for text in _BODY_TEXT(root) if text not in unseen]).split())


def _looks_not_found(root: Any) -> bool:
    """Whether a 2xx page says it is a "page not found" page: its ``<title>`` (or a part of it) or first ``<h1>`` is such a
    phrase and nothing else, and it has little other text outside navigation, header and footer. English and a few other
    languages; it prefers to miss a page over flagging a real one."""
    heading = root.find(".//h1")
    title = " ".join((root.findtext(".//title") or "").split())     # first: a long run of spaces takes the split quadratic time
    parts = [_said(part) for part in _TITLE_PARTS.split(title)]
    head = _said("".join(heading.itertext())) if heading is not None else ""
    said = any(_NOT_FOUND_TEXT.fullmatch(text) for text in (*parts, head) if text) or (
        head in _NOT_FOUND_HINT and any(part in _NOT_FOUND_HINT for part in parts)
        and "404" in (head, *parts))
    # the length tests run only for a page that says it is missing
    return (said and len(_visible_text(root)) <= _NOT_FOUND_MAX_PAGE
            and len(" ".join("".join(_OWN_TEXT(root)).split())) <= _NOT_FOUND_MAX_TEXT)


def _content_key(root: Any) -> Optional[bytes]:
    """What a page shows, as a hash: its visible text (white space aside) and the addresses of its images and frames; ``None`` for too little."""
    text = _visible_text(root)
    if len(text) < _REPEAT_MIN_TEXT:
        return None
    digest = hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16)
    shown = [value for el in root.iter(*_PICTURES) for name, value in el.attrib.items() if "src" in name]     # data-src, srcset ...
    digest.update("\n".join(shown).encode("utf-8", "surrogatepass"))
    return digest.digest()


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
        cache: Optional["ResponseCache"] = None,
        focus: Optional[Focus] = None,
        stop_after_matches: Optional[int] = None,
        page_checks: bool = True,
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

        ``cache``: a ``ResponseCache`` every plain GET goes through (see it): it can answer from an earlier crawl, or ask the
        site whether the page changed. ``stats.cached`` / ``stats.unchanged`` count those answers.

        ``requests_per_minute``: passed to the ``OmniClient`` the engine creates (see ``OmniClient``); an injected ``client`` is
        configured by the caller, so the value is not applied to it (no double limiting).

        ``focus``: crawl the most promising links first. A keyword, a list of keywords, or a scorer
        ``callable(url, link_text) -> number`` (see ``omniscrape.crawler.scoring``). Every request is scored, the built-in
        scorer by the words of its address and, for links from ``LinkExtractor``, of its link text. ``Request.priority``
        still wins: the score only orders requests of equal priority. With a focus, links are not discarded once
        ``max_pages`` of them are queued (a better one may come later). Scores are saved with a queue file; resuming with a
        different ``focus`` does not rescore requests already queued.

        ``stop_after_matches``: fetch nothing new once this many parsed pages of this run match the focus
        (``stats.matches``; pages already in flight still finish). A page matches when all the words of one keyword are in
        its address or ``<title>`` (a custom scorer: its ``matches(url, title)``, else a score above 0). The rest stays
        pending, so a queue file can be resumed.

        ``page_checks``: report repeated content and "not found" pages served with a 2xx status (see the module docstring).
        Pages are compared within one run; the first URL with a text is remembered, for up to 100,000 distinct ones."""
        if isinstance(block_pause_s, bool) or not isinstance(block_pause_s, (int, float)) or not 0 <= block_pause_s <= 60:
            raise ConfigError(f"block_pause_s must be between 0 and 60 seconds (0 disables it), got {block_pause_s!r}")
        if max_browser_pages is not None and (isinstance(max_browser_pages, bool) or not isinstance(max_browser_pages, int)
                                              or max_browser_pages < 0):
            raise ConfigError(f"max_browser_pages must be an integer >= 0 (or None for no limit), got {max_browser_pages!r}")
        DomainRateLimiter(requests_per_minute)           # validates it now (ConfigError), not when the crawl starts
        if stop_after_matches is not None:
            if focus is None:
                raise ConfigError("stop_after_matches needs focus=: there is nothing to match without it")
            if isinstance(stop_after_matches, bool) or not isinstance(stop_after_matches, int) or stop_after_matches < 1:
                raise ConfigError(f"stop_after_matches must be an integer >= 1, got {stop_after_matches!r}")
        self._scorer = None if focus is None else make_scorer(focus)
        self.stop_after_matches = stop_after_matches
        self.page_checks = page_checks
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
        self.cache = cache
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
        self._halted = False                                # nothing new is fetched (stop_after_matches)
        self._closing = False                               # the crawl is being cancelled or aborted
        self._blocked: set[asyncio.Task] = set()            # workers waiting for room in the stream() buffer
        self._content: dict[bytes, str] = {}                # content hash -> the first URL that showed it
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
        self._cache_off = False                            # said once that a sent form ended the use of the cache
        self._browser_used = 0
        self._browser_missing: Optional[str] = None
        self._shells: Counter = Counter()                  # URL pattern -> pages that needed rendering
        self._direct: Counter = Counter()                  # URL pattern -> pages due to skip the HTTP attempt
        self._fine_patterns: set[str] = set()              # URL patterns with a page that was fine over HTTP
        self._monitor: Optional[Any] = None                # the client's DefenseMonitor, when recording is on
        self._run_id = 0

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
        self._monitor = getattr(self.client, "monitor", None)
        self._run_id = int(time.time() * 1000) * 1000 + next(_RUNS) % 1000       # apart also when started together; below 2**53
        queue: Optional[RequestQueue] = None
        try:
            queue = self.queue = RequestQueue(self.queue_path, autocommit=False)
            self.robots = _Robots(self.client, self.user_agent) if self.obey_robots else None
            if await self._prepare_queue():
                logger.info(f"Crawl '{self.spider.name}' started (concurrency={self.concurrency}, robots={self.obey_robots})")
                await self._run_workers()
        finally:
            cleanup_error = await self._close_all(queue)
        if cleanup_error is not None:
            raise cleanup_error
        logger.info(f"Crawl '{self.spider.name}' finished: {self.stats.to_dict()}")
        return self.stats

    def _report_progress(self, final: bool = False) -> None:
        if self._monitor is not None:
            self._monitor.record_crawl_progress({**self.stats.to_dict(), "queued": len(self.queue)},
                                                run_id=self._run_id, final=final)

    async def stream(self, max_buffered: int = 100) -> AsyncIterator[Any]:
        """Run the crawl and yield items as they are scraped.

        At most ``max_buffered`` items wait to be read: with a slower reader the pages being handled wait for room and no
        further ones are started, so the memory used stays bounded. A page whose items were still waiting for room when the
        crawl was closed stays pending (a queue file fetches it again).

        If the crawl fails before it starts (e.g. an unknown ``default_session``), the error is raised here
        instead of leaving the consumer waiting forever. Closing the generator (``aclose()``, or leaving a ``async with
        contextlib.aclosing(engine.stream())`` block early) cancels the crawl.
        """
        if isinstance(max_buffered, bool) or not isinstance(max_buffered, int) or max_buffered < 1:
            raise ConfigError(f"max_buffered must be an integer >= 1, got {max_buffered!r}")
        items: asyncio.Queue = asyncio.Queue(maxsize=max_buffered)
        self._item_queue = items
        task = asyncio.create_task(self.run())
        getter: Optional[asyncio.Future] = None
        try:
            while True:
                if not items.empty():
                    yield items.get_nowait()
                    continue
                if task.done():
                    break
                getter = asyncio.ensure_future(items.get())
                await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    yield getter.result()
                else:
                    getter.cancel()
            await task                                  # raises what ended the crawl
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
        counts = (self.robots is None or rules is not None) and not req.meta.get("_no_budget")     # e.g. a child sitemap
        # A focused crawl keeps them all: a link found later may well score higher than those already queued.
        if (counts and self.max_pages is not None and self.queue_path is None and self._scorer is None
                and self._scheduled >= self.max_pages):
            self.stats.filtered_budget += 1
            return False
        if self._scorer is not None and (req.dont_filter or not self.queue.has_seen(req.fingerprint())):
            req._score = self._judge(score_link, req.url, req._link_text)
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
                if _data_limit_reached(self.client):        # a sitemap may be missing: seed again on resume
                    return
                self._unseeded -= 1
                if not self._unseeded:
                    self.queue.set_meta("seeded", "1")
        except ProxyDataLimitError as exc:
            self._stop_for_data(exc)
        except Exception as exc:
            self._fatal = exc
        finally:
            self._preps.pop(base, None)
            self.queue.commit()                  # what the sitemaps added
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
            limit = (self.max_pages if self._scorer is None else None) or 50_000     # a focused crawl picks from all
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
        """A ready site with nothing in flight whose best request has at least ``priority``. A ``focus`` score does not count here:
        a slow site with better links must not take the last free worker as well."""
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
        self._stop = self._closing = True
        for worker in workers:
            # one waiting for room in a stream() buffer is cancelled too: the reader may be gone
            if worker not in self._emitting or worker in self._blocked:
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
        if queue is not None:
            self._report_progress(final=True)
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
                    budget_left = not self._halted and (self.max_pages is None or self._started_fetches < self.max_pages)
                    picked = await self._select() if budget_left else None
                    if picked:
                        self._in_flight += 1
                        self._started_fetches += not picked[2].meta.get("_no_budget")
                        break
                    if self._in_flight == 0 and not +self._seeding and (
                            not budget_left or (not len(self.queue) and not self._preps)):
                        self._stop = True
                        self._cond.notify_all()
                        return
                    self._arm_alarm()
                    self.queue.commit()          # no transaction stays open while this worker has nothing to do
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
            except ProxyDataLimitError as exc:
                self.queue.restore(key, req)                      # still pending, in the file too
                self._stop_for_data(exc)
            except Exception as exc:  # never let one page kill a worker
                logger.error(f"Unhandled error processing {req.url}: {exc}")
                self.stats.failed += 1
                self.queue.mark_failed(key)
            finally:
                self.queue.commit()              # the page's new links and its done mark, together
                self._emitting.discard(task)
                async with self._cond:
                    self._in_flight -= 1
                    self._cond.notify_all()

    def _stop_for_data(self, exc: BaseException) -> None:
        """The proxy data limit is used up: fetch nothing new and end the crawl with the rest pending."""
        if not self.stats.data_limit_reached:
            logger.warning(f"Crawl '{self.spider.name}' stops: {exc}")
        self.stats.data_limit_reached = self._halted = True

    # ------------------------------------------------------------------ fetching
    def _can_render(self) -> bool:
        return self._browser_missing is None and (self.max_browser_pages is None or self._browser_used < self.max_browser_pages)

    def _cache_variant(self, headers: Optional[dict[str, str]], extra: dict[str, Any]) -> Optional[str]:
        """What tells apart two answers for one URL, or ``None`` when the answer is personal and must not be cached."""
        given = {**(getattr(self.client, "headers", None) or {}), **(headers or {})}
        setup = getattr(self.client, "fetcher_options", None) or {}
        names = {k.lower() for sent in (given, *(o.get("default_headers") or {} for o in setup.values())) for k in sent}
        if names & _PERSONAL_HEADERS or any(extra.get(k) for k in _PERSONAL_OPTIONS) or getattr(self.client, "_state", None):
            return None
        if getattr(self.client, "_sent_body", False):
            if not self._cache_off:
                self._cache_off = True
                logger.info("The crawl cache is not used from here on: a form was sent, so pages may belong to a login")
            return None
        if any(options.get(k) for options in setup.values() for k in _PERSONAL_FETCHERS):
            return None
        proxy = getattr(self.client, "proxy", None)              # another country may get another page
        shape = {"proxy": repr(proxy), "headers": sorted((k.lower(), str(v)) for k, v in given.items()), "options": sorted((k, repr(v)) for k, v in extra.items()),
                 "fetchers": sorted((name, sorted((k, repr(v)) for k, v in options.items())) for name, options in setup.items() if options)}
        return hashlib.sha256(repr(shape).encode()).hexdigest() if given or extra or proxy or shape["fetchers"] else ""

    async def _fetch_cached(self, req: Request, tier: Any, headers: Optional[dict[str, str]], extra: dict[str, Any]) -> FetchResult:
        variant = (self._cache_variant(headers, extra)
                   if self.cache is not None and req.method.upper() == "GET" and req.body_bytes() is None else None)
        if self.cache is None or variant is None:
            return await self._fetch_page(req, tier, headers, extra)

        async def download(validators: Optional[dict[str, str]] = None) -> FetchResult:
            result = await self._fetch_page(req, tier, headers, extra, validators)
            if getattr(self.client, "_sent_body", False):          # sent while this request waited (a retry, a permit)
                result._cache_state = "personal"
            return result

        return await self.cache.fetch(req, download, tier=tier, variant=variant)

    async def _fetch_page(self, req: Request, tier: Any, headers: Optional[dict[str, str]], extra: dict[str, Any],
                          validators: Optional[dict[str, str]] = None) -> FetchResult:
        one_event = getattr(self.client, "_one_event", None)
        if tier is None and one_event is not None:         # HTTP and browser fetches of one page are one monitoring event
            return await one_event(req.url, lambda: self._fetch(req, tier, headers, extra, validators))
        return await self._fetch(req, tier, headers, extra, validators)

    async def _fetch(self, req: Request, tier: Any, headers: Optional[dict[str, str]], extra: dict[str, Any],
                     validators: Optional[dict[str, str]] = None) -> FetchResult:
        """One page. With ``tier=None`` the engine takes the client's HTTP-to-browser escalation apart, so that it can count
        browser pages against the budget and go straight to the browser for URL patterns that are all shells. ``validators``
        (``If-None-Match`` ...) go to plain HTTP requests only: a browser fails on a 304, and would send them with every script."""
        client: Any = self.client
        url, method = req.url, req.method
        asking = headers
        if validators:
            replaced = {k.lower() for k in validators}
            asking = {**{k: v for k, v in (headers or {}).items() if k.lower() not in replaced}, **validators}
        if tier is not None:
            return await client.fetch(url, tier=tier, headers=asking if tier_of(tier) == 1 else headers, method=method, **extra)
        pattern = _url_pattern(url)
        if not validators and pattern not in self._fine_patterns and self._shells[pattern] >= _LEARN_AFTER and self._can_render():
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
        result = await client.fetch(url, tier=1, headers=asking, method=method, **extra)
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
        except ProxyDataLimitError:
            raise                        # the page stays pending: an unrendered copy is not what was asked for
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
            self.throttle.pause(site_of(url), _retry_after(result))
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
        asked = True                                         # False: a cache answered, which says nothing about the site
        try:
            tier, headers, extra = self._session_options(req)
            result: FetchResult = await self._fetch_cached(req, tier, headers, extra)
            status = result.status_code
            limiter = getattr(self.client, "_rate_limiter", None)
            if result.latency_ms > 0 or getattr(limiter, "enabled", False):
                latency_s = max(result.latency_ms, 0.0) / 1000.0     # the fetch itself, without any wait for a request permit
            blocked = detected_block(result)
            asked = not result.from_cache
        except ProxyDataLimitError:
            raise                                             # not a failed page: see ``_worker``
        except Exception as exc:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise asyncio.CancelledError() from exc       # not a failed page: it stays pending
            self.stats.failed += 1
            self.queue.mark_failed(key)
            self.queue.commit()                              # before the spider's own code, which may take long
            await self.spider.on_error(req, exc)
            return
        finally:
            # AutoThrottle adapts to the server's latency: the fetch's own (``result.latency_ms``), not the wall time, which
            # would include the ``requests_per_minute`` wait and make the delay chase our own limiter. A failed fetch has no
            # latency, and neither has a custom fetcher that reports none (when no request limit is set its wall time stands).
            elapsed_s = latency_s if latency_s is not None else ((time.perf_counter() - started) if started else None)
            pause = 0.0
            if status in (429, 503):
                pause = _retry_after(result)
            if blocked and self.block_pause_s > 0:
                pause = max(pause, self.block_pause_s)       # the longer wait wins; ``pause`` caps it at 60 s
            if pause and asked:
                self.throttle.pause(site, pause)
            self.throttle.release(site, elapsed_s if asked else None, status if asked else None)
            self._active[site] -= 1
            self._parked.discard(site)
            self.queue.unhold(site)                          # its readiness changed: look again
            if self.queue.has_site(site):
                await self._wake()

        self.stats.status_counts[result.status_code] += 1
        if result.from_cache:
            self.stats.cached += 1
        elif result.unchanged:
            self.stats.unchanged += 1
        elif result.fetcher_tier in (2, 3):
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
        if self.stats.pages % 50 == 0:
            self._report_progress()
        if self.page_checks:
            self._check_page(result, selector, final)
        if self._scorer is not None:
            self._count_match(selector, final)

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

    def _check_page(self, result: FetchResult, selector: Selector, url: str) -> None:
        kind = next((v for k, v in result.headers.items() if k.lower() == "content-type"), "")
        if kind and "html" not in kind.lower():
            return
        found: list[str] = []
        if _looks_not_found(selector.root):
            self.stats.soft_404_pages += 1
            found.append(f"{NOT_FOUND_WARNING}: {url} says there is no such page, with HTTP {result.status_code}")
        key = _content_key(selector.root)
        if key is not None:
            first = self._content.get(key)
            if first is None:
                if len(self._content) < _REPEAT_MEMORY:
                    self._content[key] = url
            elif first != url:
                self.stats.repeated_pages += 1
                found.append(f"{REPEATED_WARNING}: {url} shows the same text and images as {first}")
        if found:
            result.warnings = [*result.warnings, *found]          # a new list: a cache may hold the old one

    def _judge(self, ask: Callable[..., Any], url: str, text: str) -> Any:
        """The scorer's answer; its own error costs the URL its rank, never a page or its items."""
        try:
            return ask(self._scorer, url, text)
        except Exception as exc:
            logger.error(f"The focus scorer failed for {url}: {type(exc).__name__}: {exc}")
            return 0.0

    def _count_match(self, selector: Selector, url: str) -> None:
        title = selector.root.findtext(".//title") or ""
        if self._judge(page_matches, url, " ".join(title.split())):
            self.stats.matches += 1
            if self.stop_after_matches is not None and self.stats.matches >= self.stop_after_matches and not self._halted:
                self._halted = True
                logger.info(f"{self.stats.matches} pages match the focus: no more pages are fetched")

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
            await self._put_item(self._item_queue, item)
        return stored

    async def _put_item(self, items: asyncio.Queue, item: Any) -> None:
        """Hand an item to ``stream()``, waiting while its buffer is full."""
        if not items.full():
            items.put_nowait(item)
            return
        if self._closing:
            if self.storage is not None:
                return                       # stored already: finish the page, or a resume would store it twice
            raise asyncio.CancelledError("the crawl is closing")      # leaves the page pending
        task = asyncio.current_task()
        assert task is not None
        self._blocked.add(task)
        try:
            await items.put(item)
        except asyncio.CancelledError:
            if not (self._closing and self.storage is not None):
                raise
            task.uncancel()                  # as above: the item is stored, the page may finish
        finally:
            self._blocked.discard(task)
