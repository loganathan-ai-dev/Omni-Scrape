"""OmniClient: the single fetch/scrape path used by the public API, crawler, CLI and MCP.

It owns long-lived fetchers (one per engine, reused across requests) and applies, in order:
circuit breaker -> proxy selection -> fetch -> retry on transport errors / 429 / 5xx (and a pool proxy's 407) ->
escalation (JavaScript rendering automatically; never to the stealth tier because of a block) -> DLQ on final failure.
A per-domain ``requests_per_minute`` limit, if set, is applied once per logical ``fetch()``.
"""

import asyncio
import inspect
import math
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Callable, Optional, Union
from urllib.parse import urljoin, urlsplit

from omniscrape.classifier.detector import BlockInfo, ChallengeEvent, assess_result, diagnose_block
from omniscrape.classifier.models import ChallengeType, DefenseAssessment
from omniscrape.classifier.strategies import (
    EscalationStrategy,
    is_blocked,
    is_clean_success,
    warn_allow_stealth_deprecated,
)
from omniscrape.crawler.throttle import DomainRateLimiter, DomainThrottle
from omniscrape.exceptions import (
    ConfigError,
    ConnectionTimeoutError,
    DNSResolutionError,
    NetworkError,
    RateLimitError,
    ServerError,
    SSLHandshakeError,
)
from omniscrape.fetchers.base import BaseFetcher, keep_raw_body
from omniscrape.fetchers.cookies import synthesized_jar
from omniscrape.fetchers.pool import ProxyDataLimitError, ProxyPoolManager
from omniscrape.fetchers.proxy import parse_proxy, scrub, scrub_exception
from omniscrape.fetchers.registry import create_fetcher, get_spec
from omniscrape.fetchers.state import load_storage_state, matching_state_cookies
from omniscrape.models import DefenseSystem, FetchResult, ScrapeResult
from omniscrape.observability.logging import get_logger
from omniscrape.observability.suppress import suppress_defense_monitoring
from omniscrape.resilience.circuit_breaker import CircuitBreaker
from omniscrape.resilience.dead_letter import DeadLetterQueue
from omniscrape.resilience.retry import with_retry

logger = get_logger("omniscrape.client")

if TYPE_CHECKING:
    from omniscrape.observability.defense import DefenseMonitor

RETRY_STATUSES = {408, 500, 502, 503, 504, 520, 521, 522, 523, 524}
FetcherRef = Union[int, str]
_STATE_FETCHERS = {"browser", "stealth"}      # the fetchers that load a session state into their contexts themselves
_PROXY_SKIPS = 3             # per fetch: pool proxies that never passed the request on, replaced without using up a retry
_NOT_PASSED_ON = ("failed to connect to", "resolve proxy", "response 407", "err_proxy_connection_failed")
# transport errors that show the request was never sent (curl, httpx, Chromium): safe to repeat whatever the method
_NEVER_SENT = (*_NOT_PASSED_ON, "could not resolve host", "resolving timed out", "connect tunnel failed",
               "proxy connect aborted", "connection refused", "err_connection_refused", "err_name_not_resolved",
               "getaddrinfo failed", "name or service not known", "all connection attempts failed")
_IDEMPOTENT = {"GET", "HEAD", "OPTIONS", "TRACE", "PUT", "DELETE"}       # RFC 9110: sending it twice changes nothing more
_IN_CHALLENGE_CALLBACK: ContextVar[bool] = ContextVar("omniscrape_in_challenge_callback", default=False)
# Set by the scrape paths: ``fetch`` then parks its result here (url -> [(result, latency_ms)]) instead of recording it.
_RECORD_LATER: ContextVar[Optional[dict[str, list[tuple[FetchResult, float]]]]] = ContextVar("omniscrape_record_later", default=None)


@dataclass
class _OneEvent:
    """Set by ``_one_event`` while several fetches make up one page: ``fetch`` then records nothing itself."""
    waited: float = 0.0          # seconds spent waiting for a request permit: not part of the page's latency


_ONE_EVENT: ContextVar[Optional[_OneEvent]] = ContextVar("omniscrape_one_event", default=None)


def _sends_a_form(options: dict[str, Any]) -> bool:
    """True for a request with a body and for browser actions that type into the page: either may log the client in."""
    if str(options.get("method") or "GET").upper() not in ("GET", "HEAD") or options.get("data") or options.get("json"):
        return True
    return any(isinstance(a, dict) and str(a.get("type")).lower() in ("type", "write", "fill") for a in options.get("actions") or ())


def _check_timeout(value: Any) -> None:
    """``ConfigError`` unless ``value`` is a positive, finite number of seconds (a bool, NaN, inf, zero or a negative is not)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ConfigError(f"timeout must be a positive number of seconds, got {value!r}")


def _retry_after_seconds(value: Optional[str]) -> Optional[float]:
    """The wait a ``Retry-After`` header asks for, in seconds; ``None`` when it is absent, unparseable, not finite
    (``nan``, ``inf``) or negative (a malformed header must never turn into a NaN pause that cancels another pause)."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            from datetime import datetime

            seconds = max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except Exception:
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _attempt_assessment(res: FetchResult) -> Optional[DefenseAssessment]:
    """The assessment ``_fetch_once`` guards its retries with, or ``None`` for the ordinary success path: a 2xx / 3xx page a
    built-in fetcher already diagnosed (``_diagnosed``) and found clean (``defense_detected == NONE``) cannot be a block, so
    it is not assessed again (about 15 us saved on every fetch). Anything else, results of custom fetchers included, is."""
    if is_clean_success(res):
        return None
    return assess_result(res)


def _block_info(result: FetchResult) -> BlockInfo:
    """The diagnosis for a blocked result. A bare 403 / 503 that nothing recognised is ``system=NONE, kind="block"``."""
    info = diagnose_block(result.status_code, result.headers, result.html)
    if result.defense_detected == DefenseSystem.NONE:
        return info if info.blocked else BlockInfo(DefenseSystem.NONE, "block", f"HTTP {result.status_code} without a recognised block marker")
    if info.system == result.defense_detected:
        return info
    return BlockInfo(result.defense_detected, "block", result.block_reason or f"reported by the fetcher on HTTP {result.status_code}")


def _header_value(headers: Any, name: str) -> Optional[str]:
    try:
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == name and isinstance(value, str):
                return value
    except Exception:
        pass
    return None


def domain_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


class _ProxyRefused(NetworkError):
    """A pool proxy answered 407: the request never reached the site, so the retry takes another proxy."""


def _never_processed(exc: NetworkError, url: str) -> bool:
    """True when the site certainly did not process the request: it was never sent. A failure after a redirect does not
    count, however it reads: the first request had been answered."""
    if isinstance(exc, _ProxyRefused):
        return True
    cause = exc.__cause__
    if getattr(getattr(cause, "response", None), "redirect_count", 0):        # curl_cffi
        return False
    sent = getattr(cause, "_request", None)              # httpx: the request that failed, a later one after a redirect
    if sent is not None and str(sent.url).split("?")[0].rstrip("/") != url.split("?")[0].rstrip("/"):
        return False
    text = str(cause if cause is not None else exc).lower()      # the library's own words: our message holds the URL
    return any(sign in text for sign in _NEVER_SENT)


def _never_passed_on(exc: NetworkError) -> bool:
    """True when the failure shows the proxy did not send the request to the site: it could not be connected to (through a
    proxy, the only connection made is to the proxy) or it refused us. Sending the request again elsewhere repeats nothing."""
    return isinstance(exc, _ProxyRefused) or any(sign in str(exc).lower() for sign in _NOT_PASSED_ON)


def _refused_by_proxy(result: FetchResult, proxy: Optional[str]) -> bool:
    """A 407 is the proxy's own only for a plain ``http://`` page through an HTTP proxy. Inside a tunnel (``https://``, SOCKS) it
    was sent by the site, and must not move the fetch to another proxy."""
    return (result.status_code == 407 and proxy is not None and result.url.lower().startswith("http://")
            and not parse_proxy(proxy).scheme.startswith("socks"))


@dataclass
class _ProxyPin:
    """The proxy one ``fetch()`` uses on every tier and every retry. ``from_pool`` is true when it came from the pool (not from
    the caller or ``OmniClient(proxy=)``). Only after a ``NetworkError`` (the proxy itself failed) may the next attempt take
    another healthy pool proxy (``failed`` lists the ones that failed); a retry after any HTTP response (429, 5xx) and the
    escalation to the next tier never change it."""

    proxy: Optional[str]
    from_pool: bool = False
    failed: list[str] = field(default_factory=list)
    used: bool = False           # a response came through it: the rest of the fetch looks like the same visitor


def _carried_cookies(previous: FetchResult, url: str, caller: Optional[dict[str, str]] = None) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """``(cookies, session_cookies)`` of ``previous`` that may follow an escalation of ``url`` to the next tier: only when its
    final URL is on the requested host, so a cross-host redirect never hands the original host cookies the other site set.
    ``cookies`` is the plain ``name -> value`` dict (the caller's own cookies win a clash). ``session_cookies`` are the same
    cookies with their real scope for a browser: the structured jar of ``previous`` (path, ``Secure``, ``HttpOnly``), or
    host-only ``/`` cookies of its final URL's scheme and host when it has none. Identity (user agent, headers) is never
    carried: each tier keeps its own."""
    if not previous.cookies:
        return {}, []
    final_host = domain_of(previous.url) or domain_of(url)
    if final_host != domain_of(url):
        return {}, []
    mine = caller or {}
    carried = {k: v for k, v in previous.cookies.items() if k not in mine}
    if not carried:
        return {}, []
    jar = previous._cookie_jar or synthesized_jar(previous.cookies, previous.url or url)
    return carried, [c for c in jar if c["name"] in carried]


class OmniClient:
    """Reusable scraping client. Use as ``async with OmniClient() as client: ...``."""

    def __init__(
        self,
        *,
        allow_stealth: bool = False,
        retries: int = 2,
        retry_delay: float = 1.0,
        timeout: float = 30.0,
        headers: Optional[dict[str, str]] = None,
        proxy: Optional[str] = None,
        proxy_pool: Optional[ProxyPoolManager] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        dead_letter: Optional[DeadLetterQueue] = None,
        fetcher_options: Optional[dict[FetcherRef, dict[str, Any]]] = None,
        cache_responses: bool = False,
        on_challenge: Optional[Callable[[ChallengeEvent], Any]] = None,
        state: Optional[Union[str, "os.PathLike[str]", dict]] = None,
        requests_per_minute: Optional[int] = None,
        monitor: Optional["DefenseMonitor"] = None,
    ):
        """``allow_stealth`` is deprecated and does nothing: a blocked page is never re-fetched with the stealth tier (pick
        ``tier=3`` yourself). Passing ``True`` logs one deprecation line to stderr per process.

        ``proxy`` (also per fetch) takes any format of ``parse_proxy`` (``host:port:user:pass``, ``user:pass@host:port``,
        a URL); bad input is a ``ConfigError`` that does not repeat it. ``proxy_pool``: each fetch gets one proxy of the
        pool; a network error or a 407 counts against it and the retry takes another.

        ``cache_responses``: remember ``ETag`` / ``Last-Modified`` pages of GET requests without a body and revalidate them.

        ``requests_per_minute``: at most this many logical fetches per minute per hostname (a sliding 60-second window; an
        integer >= 1, else ``ConfigError``; ``None`` = no limit). One permit per ``fetch()`` call, whatever its tiers and
        retries, so ``fetch_many``, ``scrape*`` (a ``scrape()`` auto-render re-fetch shares its permit) and the crawler's
        robots.txt / sitemap fetches are all paced. Per client, so per process.

        ``state``: a session recorded by a person (``omniscrape session URL --save FILE`` / ``record_session``): a
        Playwright storage-state file (or dict), read and validated once here (a missing or malformed file is a
        ``ConfigError``). The browser tiers load it into their contexts (unless ``fetcher_options`` names a
        ``storage_state`` of its own); the HTTP tier sends only the cookies that match the request URL (domain and
        subdomain, path, ``secure`` only over https, not expired), under the caller's ``cookies=`` and the cookies carried
        from an earlier tier. The file holds login cookies: keep it private and out of version control.

        ``on_challenge``: a sync or async callable that receives a ``ChallengeEvent(url, status_code, block, tier)`` once
        per ``fetch()`` whose final response is blocked (a challenge, CAPTCHA or access-denied page recognised by the
        diagnosis, or a bare 403, after any escalation has finished; a bare 503 maintenance page is not reported;
        ``fetch_many``, ``scrape*`` and the crawler reach it through ``fetch``). It is for telling a person or a log that a
        site blocks you. A synchronous callback runs on the event loop (keep it short; use an async one to do I/O). Fetches
        the callback itself makes do not notify again. Its return value is ignored, an exception it raises is logged to
        stderr and never propagates, and it cannot retry, change the request or hand back cookies: OmniScrape does not
        solve challenges."""
        if timeout is not None:
            _check_timeout(timeout)
        if allow_stealth:
            warn_allow_stealth_deprecated()
        switch = os.environ.get("OMNISCRAPE_DEFENSE_MONITOR", "").strip().lower()
        if monitor is None and switch not in ("0", "false", "off", "no") and (switch or os.environ.get("OMNISCRAPE_DEFENSE_DB")):
            from omniscrape.observability.defense import monitor_from_settings

            monitor = monitor_from_settings()       # None unless it really is switched on
        self.monitor = monitor
        self.allow_stealth = allow_stealth          # deprecated: kept so existing code that reads it still works
        self.requests_per_minute = requests_per_minute
        self._rate_limiter = DomainRateLimiter(requests_per_minute)
        self.retries = retries
        self.retry_delay = retry_delay
        self.timeout = timeout
        self.headers = dict(headers or {})
        self.proxy = parse_proxy(proxy) if proxy else None
        self.proxy_pool = proxy_pool
        self._unclear: dict[str, set[str]] = {}      # domain -> proxies that failed on it since it last answered (``_site_fault``)
        self.circuit_breaker = circuit_breaker
        self.dead_letter = dead_letter
        self.fetcher_options = {get_spec(k).name: v for k, v in (fetcher_options or {}).items()}
        self.cache_responses = cache_responses
        self.on_challenge = on_challenge
        self._state: Optional[dict[str, Any]] = load_storage_state(state) if state is not None else None
        self._response_cache: dict[str, tuple[Optional[str], Optional[str], FetchResult]] = {}
        self._fetchers: dict[str, BaseFetcher] = {}
        self._sent_body = False         # a form was sent: the cookies kept since then may be a login (read by the crawl cache)
        self._lock = asyncio.Lock()
        self._browser_missing: Optional[str] = None        # set once the browser tier failed to start: do not try again

    # ------------------------------------------------------------------ lifecycle
    async def __aenter__(self) -> "OmniClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        fetchers, self._fetchers = list(self._fetchers.values()), {}
        for fetcher in fetchers:
            try:
                await fetcher.close()
            except Exception as exc:  # pragma: no cover - best-effort cleanup
                logger.warning(f"Error closing fetcher {fetcher!r}: {exc}")

    async def get_fetcher(self, ref: FetcherRef) -> BaseFetcher:
        """Return the shared fetcher instance for a tier number or registered name."""
        spec = get_spec(ref)
        async with self._lock:
            if spec.name not in self._fetchers:
                options = self.fetcher_options.get(spec.name, {})
                if self._state is not None and spec.name in _STATE_FETCHERS and "storage_state" not in options:
                    options = {**options, "storage_state": self._state}     # an explicit storage_state wins
                self._fetchers[spec.name] = create_fetcher(spec.name, **options)
            return self._fetchers[spec.name]

    # ------------------------------------------------------------------ fetching
    async def fetch(
        self,
        url: str,
        tier: Optional[FetcherRef] = None,
        *,
        headers: Optional[dict[str, str]] = None,
        proxy: Optional[str] = None,
        timeout: Optional[float] = None,
        allow_stealth: Optional[bool] = None,
        **kwargs: Any,
    ) -> FetchResult:
        """Fetch ``url``. ``tier=None`` starts at tier 1 and escalates to the browser tier for a JavaScript page (never to the
        stealth tier because of a block; ``allow_stealth`` is deprecated and ignored).

        A POST or PATCH (any method that is not idempotent) is retried only when the site certainly did not process it
        (the connection, the name lookup or the proxy failed) or answered 429; pass ``retry_non_idempotent=True`` to retry
        it like a GET. The browser tiers only do GET: another method with ``tier=2`` or ``3`` is a ``ConfigError``, and
        tier 1 never escalates it.

        ``keep_body=True``: the built-in HTTP and httpx fetchers also keep the raw response bytes (``result._body``)."""
        if timeout is not None:
            _check_timeout(timeout)
        if allow_stealth:
            warn_allow_stealth_deprecated()
        if _sends_a_form(kwargs):
            self._sent_body = True
        started = 0.0 if self.monitor is None else time.perf_counter()
        one = None if self.monitor is None else _ONE_EVENT.get()
        try:
            if self._rate_limiter.requests_per_minute is not None:
                domain = domain_of(url)
                if self.circuit_breaker:
                    self.circuit_breaker.check(domain)          # an open breaker refuses before a permit is taken or a wait begins
                await self._rate_limiter.acquire(domain)    # one permit per logical fetch (not per tier or retry)
                if self.monitor is not None:
                    began, started = started, time.perf_counter()           # the wait for a permit is not the fetch's latency
                    if one is not None:
                        one.waited += started - began
            result = await self._fetch_chain(url, tier, headers=headers, proxy=proxy, timeout=timeout, **kwargs)
        except Exception as exc:
            if self.monitor is not None and one is None and not isinstance(exc, ProxyDataLimitError):
                self._record(exc, url, (time.perf_counter() - started) * 1000)
            raise
        if self.monitor is not None and one is None:
            latency = (time.perf_counter() - started) * 1000
            parked = _RECORD_LATER.get()
            if parked is None:
                self._record(result, url, latency)
            else:
                parked.setdefault(url, []).append((result, latency))
        if self.on_challenge is not None and not _IN_CHALLENGE_CALLBACK.get() and is_blocked(result):
            await self._notify_challenge(url, result)
        return result

    def _record(self, outcome: Union[FetchResult, BaseException], url: str, latency_ms: float) -> None:
        assert self.monitor is not None
        try:
            has_state = bool(self._state and matching_state_cookies(self._state["cookies"], url))
        except ValueError:                       # not a URL: the fetch failed on it as well
            has_state = False
        self.monitor.record_fetch(outcome, url=url, latency_ms=latency_ms, has_state=has_state)

    async def _one_event(self, url: str, fetch: Callable[[], Awaitable[FetchResult]]) -> FetchResult:
        """Run ``fetch``, which may fetch ``url`` several times (the crawler tries HTTP, then a browser), and record one
        monitoring event for the page: the result it returns, or the error it raises."""
        if self.monitor is None:
            return await fetch()
        one = _OneEvent()
        token = _ONE_EVENT.set(one)
        started = time.perf_counter()
        outcome: Union[FetchResult, BaseException, None] = None      # stays if cancelled: the page is fetched again later
        try:
            result = outcome = await fetch()
            return result
        except ProxyDataLimitError:
            raise
        except Exception as exc:
            outcome = exc
            raise
        finally:
            _ONE_EVENT.reset(token)
            if outcome is not None:
                self._record(outcome, url, (time.perf_counter() - started - one.waited) * 1000)

    @contextmanager
    def _record_later(self) -> Iterator[dict[str, list[tuple[FetchResult, float]]]]:
        """For the scrape paths: inside, ``fetch`` parks its results instead of recording them, so that ``_finish_recorded``
        can record the one actually chosen. What is still parked on the way out (a failure, a cancellation) is recorded then:
        those pages were fetched."""
        parked: dict[str, list[tuple[FetchResult, float]]] = {}
        token = _RECORD_LATER.set(None if self.monitor is None else parked)
        try:
            yield parked
        finally:
            _RECORD_LATER.reset(token)
            for url, entries in parked.items():
                for result, latency in entries:
                    self._record(result, url, latency)
            parked.clear()

    def _record_proxy(self, chosen: Optional[str], from_pool: bool, outcome: str, latency_ms: Optional[float] = None) -> None:
        """Proxy health for the monitor, for pool and explicit proxies. The id keeps the scheme, so that a one-word host is
        recognised, and is the pool's own credential-free id where it has one, so two credentials on one gateway stay apart."""
        if self.monitor is None or not chosen:
            return
        parsed = parse_proxy(chosen)
        name = self.proxy_pool.proxy_id(chosen) if from_pool and self.proxy_pool is not None else parsed.id
        self.monitor.record_proxy(f"{parsed.scheme}://{name}", outcome, latency_ms)

    async def _notify_challenge(self, url: str, result: FetchResult) -> None:
        callback = self.on_challenge
        if callback is None:
            return
        info = _block_info(result)
        if not info.blocked and result.status_code != 403:
            return                               # a bare 503 (maintenance, overload) is not a challenge
        token = _IN_CHALLENGE_CALLBACK.set(True)       # a fetch made inside the callback must not notify again
        later = _RECORD_LATER.set(None)                # ... and is a fetch of its own: recorded as usual
        one = _ONE_EVENT.set(None)
        try:
            event = ChallengeEvent(url=result.url or url, status_code=result.status_code, block=info, tier=result.fetcher_tier)
            with suppress_defense_monitoring(False):   # its fetches are recorded even when a robots.txt was blocked
                outcome = callback(event)
                if inspect.isawaitable(outcome):
                    await outcome
        except Exception as exc:                 # a callback must never break a fetch
            logger.warning(f"on_challenge callback failed for {url}: {type(exc).__name__}: {exc}")
        finally:
            _ONE_EVENT.reset(one)
            _RECORD_LATER.reset(later)
            _IN_CHALLENGE_CALLBACK.reset(token)

    async def _fetch_chain(
        self,
        url: str,
        tier: Optional[FetcherRef],
        *,
        headers: Optional[dict[str, str]],
        proxy: Optional[str],
        timeout: Optional[float],
        carry_from: Optional[FetchResult] = None,
        pin: Optional[_ProxyPin] = None,
        **kwargs: Any,
    ) -> FetchResult:
        """``carry_from`` / ``pin`` (private): the earlier result whose cookies the first call of this chain carries, and the
        proxy that visitor used (the ``scrape()`` auto-render re-fetch passes both, so it looks like the same visitor)."""
        domain = domain_of(url)
        if self.circuit_breaker:
            self.circuit_breaker.check(domain)

        merged_headers = {**self.headers, **(headers or {})}
        pin = pin or self._pin_proxy(proxy, domain)   # one proxy for every tier of this fetch: the tiers look like one visitor
        current: FetcherRef = tier if tier is not None else 1
        tried: set[str] = set()
        previous: Optional[FetchResult] = None
        while True:
            call_kwargs = kwargs
            source = previous or carry_from
            if source is not None:                    # an escalation: the session cookies come along, the caller's win
                carried, session = _carried_cookies(source, url, kwargs.get("cookies"))
                if carried:
                    call_kwargs = {**kwargs, "cookies": {**carried, **(kwargs.get("cookies") or {})}, "session_cookies": session}
            if self._state is not None and get_spec(current).name not in _STATE_FETCHERS:
                # an HTTP-style tier: only the saved cookies that match this URL, under the carried and the caller's
                picked = matching_state_cookies(self._state["cookies"], url)
                if picked and get_spec(current).name == "http":
                    # tier 1 keeps each cookie's real scope (host-only, path, Secure) on every redirect hop
                    call_kwargs = {**call_kwargs, "state_cookies": picked}
                elif picked:
                    # other HTTP-style fetchers (httpx) drop per-request cookies after a redirect: a plain dict is all they take
                    matching = {c["name"]: c["value"] for c in picked}
                    call_kwargs = {**call_kwargs, "cookies": {**matching, **(call_kwargs.get("cookies") or {})}}
            try:
                result = await self._fetch_once(current, url, merged_headers, pin.proxy, timeout, domain, pin=pin, **call_kwargs)
            except Exception as exc:
                if previous is None or get_spec(current).name != "browser" or not _browser_unavailable(exc) \
                        or not 200 <= previous.status_code < 300:
                    raise
                # Escalation to the browser tier needs a browser that is not installed: the page we already have beats
                # an exception (a missing stealth extra, or a blocked page, still raises).
                self._browser_missing = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120] if str(exc) else ''}"
                return self._without_browser(previous, url)
            result._proxy = pin.proxy                  # the proxy this visitor used, for a later re-fetch (see ``_finish``)
            previous = result
            tried.add(get_spec(current).name)
            if tier is not None:
                return result
            nxt = EscalationStrategy.next_tier(result)
            if str(kwargs.get("method", "GET")).upper() != "GET":
                return result                       # the browser would send a GET instead: keep the real answer
            if nxt is None or get_spec(nxt).name in tried:
                return result
            if get_spec(nxt).name == "browser" and self._browser_missing and 200 <= result.status_code < 300:
                return self._without_browser(result, url)             # the launch already failed once: do not retry it
            logger.info(f"Escalating {url} from tier {result.fetcher_tier} to tier {nxt}")
            current = nxt

    def _without_browser(self, result: FetchResult, url: str) -> FetchResult:
        message = (f"{url} looks client-rendered but no browser is available ({self._browser_missing}); returning the "
                   "unrendered page. Install it with: pip install \"omni-scraper[browser]\" && playwright install chromium")
        if message not in result.warnings:
            logger.warning(message)
        return result.model_copy(update={"warnings": [*result.warnings, message] if message not in result.warnings else list(result.warnings)})

    def _site_fault(self, exc: NetworkError, domain: str, proxy: str) -> bool:
        """True when a failure through ``proxy`` is put down to the site: the proxy is not blamed and not replaced.

        A proxy that cannot be reached is at fault. A TLS failure inside the tunnel is the site's. A reset, a timeout or a refused
        tunnel can be either: the first two proxies are blamed, after that it is the site, until the site answers again."""
        if _never_passed_on(exc):
            return False
        if isinstance(exc, SSLHandshakeError) and parse_proxy(proxy).scheme != "https":
            return True
        return self._two_failed(domain, proxy)

    def _two_failed(self, domain: str, proxy: str) -> bool:
        seen = self._unclear.setdefault(domain, set())
        if len(seen - {proxy}) >= 2:
            return True
        seen.add(proxy)
        return False

    def _pin_proxy(self, proxy: Optional[str], domain: str) -> _ProxyPin:
        """The proxy for a whole ``fetch()``: the caller's, then ``OmniClient(proxy=)``, then one pick from the pool."""
        explicit = parse_proxy(proxy) if proxy else self.proxy
        if explicit or self.proxy_pool is None:
            return _ProxyPin(explicit)
        return _ProxyPin(self.proxy_pool.get_proxy(domain), from_pool=True)

    async def _fetch_once(
        self,
        ref: FetcherRef,
        url: str,
        headers: dict[str, str],
        proxy: Optional[str],
        timeout: Optional[float],
        domain: str,
        *,
        pin: Optional[_ProxyPin] = None,
        **kwargs: Any,
    ) -> FetchResult:
        fetcher = await self.get_fetcher(ref)
        last: dict[str, FetchResult] = {}
        pin = pin or self._pin_proxy(proxy, domain)
        network_failed = False
        skips = _PROXY_SKIPS
        method = str(kwargs.get("method", "GET")).upper()
        repeatable = bool(kwargs.pop("retry_non_idempotent", False)) or method in _IDEMPOTENT
        # only a plain GET is cached: any other request's answer depends on more than the URL
        cacheable = (self.cache_responses and method == "GET" and kwargs.get("data") is None
                     and kwargs.get("json") is None)
        params = kwargs.get("params")
        cache_key = f"{url} {sorted(dict(params).items())!r}" if cacheable and params else url
        keep_body = bool(kwargs.get("keep_body"))

        async def attempt() -> FetchResult:
            """One try; a pool proxy that did not even pass the request on is replaced at once (no retry spent, no wait)."""
            nonlocal skips
            while True:
                try:
                    return await send()
                except NetworkError as exc:
                    pool = self.proxy_pool
                    if not (skips and pool and pin.from_pool and _never_passed_on(exc)
                            and (repeatable or _never_processed(exc, url))
                            and any(p not in pin.failed for p in pool.proxies)):
                        raise
                    skips -= 1
                    logger.info(f"Trying another proxy for {url}: {exc}")

        async def send() -> FetchResult:
            nonlocal network_failed
            if network_failed and pin.from_pool and self.proxy_pool:
                # Only a NetworkError (the proxy itself failed) lets the next attempt take another healthy pool proxy; a retry
                # after any HTTP response (429, 5xx) keeps the proxy it used.
                network_failed = False
                replacement = self.proxy_pool.get_proxy(domain, exclude=pin.failed)   # prefer one that has not just failed
                if replacement:
                    pin.proxy = replacement
            pool = self.proxy_pool
            chosen = pin.proxy
            req_headers = headers
            cached_entry = self._response_cache.get(cache_key) if cacheable else None
            if cached_entry is not None and keep_body and getattr(cached_entry[2], "_body", None) is None:
                cached_entry = None                  # fetch it again: the remembered answer has no raw bytes
            if cached_entry is not None:
                etag, last_mod, _ = cached_entry
                if etag or last_mod:
                    req_headers = dict(headers)
                    if etag:
                        req_headers.setdefault("If-None-Match", etag)
                    if last_mod:
                        req_headers.setdefault("If-Modified-Since", last_mod)
            if pool and chosen:
                while await pool.acquire(chosen) and pin.from_pool and not pin.used and not pool.is_healthy(chosen):
                    pool.release(chosen)         # it failed while this request waited for a slot: do not queue up behind it
                    chosen = pin.proxy = pool.get_proxy(domain, exclude=[*pin.failed, chosen]) or chosen
            answer: Optional[FetchResult] = None
            failed = refused = False
            problem: Optional[str] = "failure"
            try:
                # counts the bytes of a pool proxy; ProxyDataLimitError before anything is sent once ``max_bytes`` is used up
                with pool.metered(chosen) if pool and chosen else nullcontext():
                    res = answer = await fetcher.fetch(
                        url, headers=req_headers or None, proxy=chosen, timeout=timeout or self.timeout, **kwargs
                    )
                refused = _refused_by_proxy(res, chosen) and not (pool and chosen and self._two_failed(domain, chosen))
            except NetworkError as exc:
                scrub_exception(exc, chosen)
                failed = network_failed = not (pool and chosen and self._site_fault(exc, domain, chosen))
                if failed and chosen and chosen not in pin.failed:
                    pin.failed.append(chosen)
                if any(sign in str(exc).lower() for sign in ("response 407", "407 proxy authentication")):     # curl, httpx
                    problem = "auth_failed"
                elif (chosen and isinstance(exc, SSLHandshakeError) and parse_proxy(chosen).scheme != "https"
                      and not _never_passed_on(exc)):
                    problem = None               # the site's own TLS error, inside the tunnel: says nothing about the proxy
                elif isinstance(exc, ConnectionTimeoutError):
                    problem = "timeout"
                if pin.from_pool and isinstance(exc, DNSResolutionError) and "resolve proxy" in str(exc).lower():
                    exc.retryable = True         # the proxy's own name did not resolve: another proxy may well work
                if not repeatable and not _never_processed(exc, url):
                    exc.retryable = False        # it may have been processed: sending it again could act twice
                raise
            except Exception as exc:
                scrub_exception(exc, chosen)     # a custom fetcher may quote the proxy it was given
                raise
            finally:
                # The one place a request through a proxy is judged: ``True`` delivered, ``False`` failed (a network error,
                # or a 407: the proxy's own auth demand), ``None`` when it says nothing about the proxy (cancelled, a local
                # error). Health is never about what the site answered: a 403, 429 or challenge page was delivered, and
                # counting it as a failure would steer the next fetch to another IP after a block (block-driven rotation).
                delivered = not refused if answer is not None else False if failed else None
                if chosen and delivered is not None:                  # pool and explicit proxies alike
                    if answer is not None and answer.status_code != 407:
                        self._unclear.pop(domain, None)
                    if pool:
                        pool.record_result(chosen, delivered, answer.latency_ms if answer and delivered else None)
                    verdict = "success" if delivered else "auth_failed" if refused else problem
                    if self.monitor is not None and verdict:
                        self._record_proxy(chosen, pin.from_pool, verdict,
                                           answer.latency_ms if answer and delivered else None)
                if pool and chosen:
                    pool.release(chosen)
                    if delivered is None:
                        pool.abandon(chosen)
            if res.status_code == 407 and chosen:        # the proxy's own page: it may echo what was sent to it
                res = res.model_copy(update={"html": scrub(res.html, chosen),
                                             "headers": {k: scrub(v, chosen) for k, v in res.headers.items()}})
                if keep_body:
                    keep_raw_body(res, res.html.encode())
                if pool and pin.from_pool and refused:
                    last["result"] = res
                    network_failed = True
                    if chosen not in pin.failed:
                        pin.failed.append(chosen)
                    raise _ProxyRefused(f"proxy {parse_proxy(chosen).masked} refused {url} with HTTP 407")
            pin.used = True
            if res.status_code == 304 and cached_entry is not None:
                res = cached_entry[2].model_copy(update={"latency_ms": res.latency_ms})
            elif cacheable and res.status_code == 200:
                h_low = {k.lower(): v for k, v in res.headers.items()}
                etag = h_low.get("etag")
                last_mod = h_low.get("last-modified")
                if etag or last_mod:
                    self._response_cache[cache_key] = (etag, last_mod, res)
            last["result"] = res
            # The retry guard: the response itself is assessed (not only ``defense_detected``, which a custom fetcher may leave
            # empty). A recognised challenge, CAPTCHA or access block is never retried; a plain 429 / transient 5xx is, and the
            # server's Retry-After is honoured (capped at 60 s by ``with_retry``).
            assessment = _attempt_assessment(res)
            if assessment is None:
                return res                      # a 2xx / 3xx page a built-in fetcher already diagnosed as ordinary: nothing to guard
            if assessment.blocked and not assessment.retry_allowed:
                return res
            if res.status_code == 429:
                if assessment.challenge_type == ChallengeType.RATE_LIMIT and assessment.retry_allowed:
                    limited = RateLimitError(f"HTTP 429 for {url}",
                                             retry_after=_retry_after_seconds(_header_value(res.headers, "retry-after")))
                    if not repeatable and (res._redirected or res.url.rstrip("/") != url.rstrip("/")):
                        limited.retryable = False      # the site answered the POST with a redirect: it may have acted
                    raise limited
                return res
            if res.status_code in RETRY_STATUSES and assessment.retry_allowed:
                error = ServerError(f"HTTP {res.status_code} for {url}", status_code=res.status_code,
                                    retry_after=_retry_after_seconds(_header_value(res.headers, "retry-after")))
                if not repeatable:
                    error.retryable = False      # the server may have acted before it failed
                raise error
            return res

        try:
            if self.retries == 0:
                result = await attempt()
            else:
                result = await with_retry(
                    attempt,
                    max_retries=self.retries,
                    initial_delay=self.retry_delay,
                    retry_on=(NetworkError, RateLimitError, ServerError),
                )
        except (ServerError, RateLimitError):
            # Retries exhausted on an HTTP status: hand back the last real response.
            self._record_failure(domain)
            return last["result"]
        except _ProxyRefused:
            return last["result"]      # no proxy accepted us: the 407 is the answer, and not the domain's fault
        except Exception as exc:
            if _browser_unavailable(exc) or isinstance(exc, ConfigError):
                raise                  # an environment or setup problem (no browser, a bad proxy), not this domain's
            self._record_failure(domain)
            if self.dead_letter:
                self.dead_letter.record(url, type(exc).__name__, str(exc))
            raise
        if self.circuit_breaker:
            if is_blocked(result):
                # A site that blocks every request should trip it. ``is_blocked`` covers every recognised block (the
                # assessment's ``blocked`` implies it) and a bare 403 / 503 / 999; a 404 or a plain 429 does not count.
                self.circuit_breaker.record_failure(domain)
            else:
                self.circuit_breaker.record_success(domain)
        return result

    def _record_failure(self, domain: str) -> None:
        if self.circuit_breaker:
            self.circuit_breaker.record_failure(domain)

    # ------------------------------------------------------------------ scraping
    async def scrape(self, url: str, tier: Optional[FetcherRef] = None, *, auto_render: bool = True,
                     **kwargs: Any) -> ScrapeResult:
        """Fetch and extract title, markdown, structured data, product/article and links.

        ``auto_render`` (default on here): when an HTTP-fetched page builds to almost nothing although it ships scripts,
        fetch it once more with the browser tier before giving up. Not used with an explicit ``tier``."""
        with self._record_later() as parked:
            fetch_res = await self.fetch(url, tier=tier, **kwargs)
            return await self._finish_recorded(url, fetch_res, auto_render and tier is None, kwargs, parked)

    async def _finish_recorded(self, url: str, fetch_res: FetchResult, auto_render: bool, kwargs: dict[str, Any],
                               parked: dict[str, list[tuple[FetchResult, float]]]) -> ScrapeResult:
        """``_finish`` plus the one monitoring event of a scrape: for the result chosen, or for the error."""
        if self.monitor is None:
            return await self._finish(url, fetch_res, auto_render, kwargs)
        entries = parked.get(url, [])
        at = next((i for i, (result, _) in enumerate(entries) if result is fetch_res), 0)
        latency = entries.pop(at)[1] if entries else fetch_res.latency_ms
        started = time.perf_counter()
        outcome: Union[FetchResult, BaseException] = fetch_res          # stays if cancelled: the page was fetched
        try:
            result, outcome = await self._finish_chosen(url, fetch_res, auto_render, kwargs)
            return result
        except Exception as exc:
            outcome = exc
            raise
        finally:
            self._record(outcome, url, latency + (time.perf_counter() - started) * 1000)

    async def _finish(self, url: str, fetch_res: FetchResult, auto_render: bool, kwargs: dict[str, Any]) -> ScrapeResult:
        # records nothing: the MCP server calls it for a page whose fetch was already recorded
        return (await self._finish_chosen(url, fetch_res, auto_render, kwargs))[0]

    async def _finish_chosen(self, url: str, fetch_res: FetchResult, auto_render: bool,
                             kwargs: dict[str, Any]) -> tuple[ScrapeResult, FetchResult]:
        result = build_scrape_result(fetch_res, url)
        if not (auto_render and fetch_res.fetcher_tier == 1 and 200 <= fetch_res.status_code < 300
                and not fetch_res.warnings and self._browser_missing is None and not is_blocked(fetch_res)
                and _looks_unrendered(result, fetch_res, kwargs)):
            return result, fetch_res
        logger.info(f"{url} built to almost no content although it ships scripts; re-fetching with the browser tier")
        try:
            rendered = await self._refetch_rendered(url, fetch_res, kwargs)
        except Exception as exc:
            if not _browser_unavailable(exc):
                logger.warning(f"Re-fetch of {url} with the browser tier failed: {exc}")
                return result, fetch_res
            self._browser_missing = f"{type(exc).__name__}"
            warned = self._without_browser(fetch_res, url)
            result.metadata["warnings"] = list(warned.warnings)
            return result, fetch_res
        better = build_scrape_result(rendered, url)
        if _text_chars(better.fit_markdown) > _text_chars(result.fit_markdown):
            return better, rendered
        return result, fetch_res

    async def _refetch_rendered(self, url: str, first: FetchResult, kwargs: dict[str, Any]) -> FetchResult:
        """The ``scrape()`` auto-render re-fetch: tier 2 through the same chain as an escalation, so it carries the first
        fetch's cookies (caller cookies win) and uses the proxy that fetch used (unless the caller named one), and looks
        like one visitor. ``on_challenge`` still fires at most once per logical fetch: here only when the first result,
        which ``fetch`` already reported if it was blocked, was not."""
        options = dict(kwargs)
        headers, proxy, timeout = (options.pop(k, None) for k in ("headers", "proxy", "timeout"))
        options.pop("allow_stealth", None)          # a deprecated no-op: it must not reach a fetcher
        pin = None
        if not (proxy or self.proxy) and first._proxy:
            pin = _ProxyPin(first._proxy, from_pool=self.proxy_pool is not None, used=True)
        rendered = await self._fetch_chain(url, 2, headers=headers, proxy=proxy, timeout=timeout, carry_from=first, pin=pin, **options)
        if self.on_challenge is not None and not _IN_CHALLENGE_CALLBACK.get() and not is_blocked(first) and is_blocked(rendered):
            await self._notify_challenge(url, rendered)
        return rendered

    async def fetch_many(
        self,
        urls: Sequence[str],
        *,
        concurrency: int = 8,
        per_domain_concurrency: int = 4,
        delay: float = 0.0,
        tier: Optional[FetcherRef] = None,
        return_exceptions: bool = False,
        **kwargs: Any,
    ) -> list[Union[FetchResult, Exception]]:
        """Fetch multiple URLs concurrently with global and per-domain politeness throttling."""

        sem = asyncio.Semaphore(max(1, concurrency))
        throttle = DomainThrottle(per_domain_concurrency=max(1, per_domain_concurrency), download_delay=delay)

        async def _one(u: str) -> Union[FetchResult, Exception]:
            dom = domain_of(u)
            async with sem:
                await throttle.acquire(dom)
                try:
                    return await self.fetch(u, tier=tier, **kwargs)
                except Exception as exc:
                    if return_exceptions:
                        return exc
                    raise
                finally:
                    throttle.release(dom)

        tasks = [asyncio.ensure_future(_one(u)) for u in urls]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            # One URL failed (or we were cancelled) and exceptions are not being collected: stop the
            # remaining downloads instead of leaving them running in the background.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def iter_fetch(
        self,
        urls: Sequence[str],
        *,
        concurrency: int = 8,
        per_domain_concurrency: int = 4,
        delay: float = 0.0,
        tier: Optional[FetcherRef] = None,
        return_exceptions: bool = False,
        **kwargs: Any,
    ) -> AsyncIterator[tuple[str, Union[FetchResult, Exception]]]:
        """Yield ``(url, FetchResult)`` pairs as each request completes so callers can process and free HTML."""

        sem = asyncio.Semaphore(max(1, concurrency))
        throttle = DomainThrottle(per_domain_concurrency=max(1, per_domain_concurrency), download_delay=delay)

        async def _one(u: str) -> tuple[str, Union[FetchResult, Exception]]:
            dom = domain_of(u)
            async with sem:
                await throttle.acquire(dom)
                try:
                    return u, await self.fetch(u, tier=tier, **kwargs)
                except Exception as exc:
                    if return_exceptions:
                        return u, exc
                    raise
                finally:
                    throttle.release(dom)

        tasks = [asyncio.create_task(_one(u)) for u in urls]
        try:
            for fut in asyncio.as_completed(tasks):
                yield await fut
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def scrape_many(
        self,
        urls: Sequence[str],
        *,
        concurrency: int = 8,
        per_domain_concurrency: int = 4,
        delay: float = 0.0,
        tier: Optional[FetcherRef] = None,
        return_exceptions: bool = False,
        auto_render: bool = False,
        **kwargs: Any,
    ) -> list[Union[ScrapeResult, Exception]]:
        """Fetch and extract structured data + Markdown for multiple URLs concurrently.

        ``auto_render`` (off here, unlike ``scrape``): re-fetch pages that built to almost nothing with the browser tier;
        it is sequential after the batch and can launch a browser, so a batch of soft-404s must opt in."""
        with self._record_later() as parked:                 # the tasks fetch_many starts inherit it
            results = await self.fetch_many(
                urls,
                concurrency=concurrency,
                per_domain_concurrency=per_domain_concurrency,
                delay=delay,
                tier=tier,
                return_exceptions=return_exceptions,
                **kwargs,
            )
            out: list[Union[ScrapeResult, Exception]] = []
            for idx, (u, res) in enumerate(zip(urls, results)):
                results[idx] = None  # allow GC of each FetchResult once converted
                out.append(res if isinstance(res, Exception)
                           else await self._finish_recorded(u, res, auto_render and tier is None, kwargs, parked))
            return out

    async def iter_scrape(
        self,
        urls: Sequence[str],
        *,
        concurrency: int = 8,
        per_domain_concurrency: int = 4,
        delay: float = 0.0,
        tier: Optional[FetcherRef] = None,
        auto_render: bool = False,
        **kwargs: Any,
    ) -> AsyncIterator[tuple[str, ScrapeResult]]:
        """Yield ``(url, ScrapeResult)`` pairs as each URL finishes (``auto_render`` as in ``scrape_many``)."""

        sem = asyncio.Semaphore(max(1, concurrency))
        throttle = DomainThrottle(per_domain_concurrency=max(1, per_domain_concurrency), download_delay=delay)

        async def _one(u: str) -> tuple[str, ScrapeResult]:
            dom = domain_of(u)
            async with sem:
                await throttle.acquire(dom)
                try:
                    with self._record_later() as parked:
                        res = await self.fetch(u, tier=tier, **kwargs)
                        return u, await self._finish_recorded(u, res, auto_render and tier is None, kwargs, parked)
                finally:
                    throttle.release(dom)

        tasks = [asyncio.create_task(_one(u)) for u in urls]
        try:
            for fut in asyncio.as_completed(tasks):
                yield await fut
        finally:
            # A failure, or the caller breaking out early, must not leave downloads running in the
            # background (they would outlive the client and raise "exception was never retrieved").
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def _looks_unrendered(result: "ScrapeResult", fetched: FetchResult, kwargs: dict[str, Any]) -> bool:
    """A page that built to (almost) nothing, with no product, article, table or list, although it ships scripts.

    Not for complete pages that are merely light (an iframe-only booking page, a form, a lightbox gallery), nor for
    non-HTML bodies, nor for requests that are not a plain GET (a browser re-fetch would repeat a side effect)."""
    from omniscrape.classifier.detector import _EXEC_SCRIPT

    content_type = next((v for k, v in fetched.headers.items() if k.lower() == "content-type"), "")
    if content_type and "html" not in content_type.lower():
        return False
    if str(kwargs.get("method", "GET")).upper() != "GET" or kwargs.get("data") or kwargs.get("json"):
        return False
    html = result.html
    if re.search(r"<iframe\b|<form\b", html, re.IGNORECASE) or len(re.findall(r"<img\b", html, re.IGNORECASE)) >= 3:
        return False
    return (_text_chars(result.fit_markdown) < 80 and result.product is None and result.article is None
            and not result.entities.tables and result.content_type == "other" and _EXEC_SCRIPT.search(html) is not None)


def _browser_unavailable(exc: BaseException) -> bool:
    """True when a fetch failed because the browser (Playwright, or its Chromium build) is not installed."""
    text = str(exc)
    return (isinstance(exc, ImportError) or "playwright install" in text or "patchright install" in text
            or "Executable doesn't exist" in text)


_MIN_PAGE_CHARS = 1500       # below this a short main-content extract is the whole page anyway
_MAIN_SHARE = 0.15           # main content covering less of the page than this may mean extract_main missed the page...
_MAIN_KEEP = 600             # ...but a main extract this long (text characters) is real content, however long the page
_FIT_FLOOR = 0.05            # a listing's containers must hold at least this share of the page text
_WORD_RE = re.compile(r"[^\W\d_]{2,}")
_LEADING_HEADING = re.compile(r"\A# [^\n]*\n+")


def _text_chars(md: str) -> int:
    """Characters a reader sees in Markdown: link targets, image syntax, table rules, list markers and emphasis do not
    count, so a table-heavy page and a prose page are measured alike."""
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", md)
    md = re.sub(r"\]\([^)]*\)", "]", md)
    md = re.sub(r"(?m)^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*$", " ", md)
    md = re.sub(r"(?m)^\s*(?:[-+*]|\d+\.)\s+", " ", md)
    md = re.sub(r"[#*_`>|\[\]]", " ", md)
    return len(" ".join(md.split()))


def _drop_images(md: str) -> str:
    return re.sub(r"!\[[^\]]*\]\([^)]*\)\s*", "", md)


def _record_titles(group: Any) -> list[str]:
    """Word-token titles of a group's records (the heading, else the longest link text)."""
    out = []
    for rec in group.records:
        heads = [e for el in rec for e in el.iter("h1", "h2", "h3", "h4", "h5", "h6")]
        cands = [" ".join(_WORD_RE.findall(e.text_content().casefold())) for e in (heads or [e for el in rec for e in el.iter("a")])]
        cands = [c for c in cands if len(c) >= 8]
        if cands:
            out.append(cands[0] if heads else max(cands, key=len))
    return out


def _listing_markdown(group: Any, page_url: str, title: str) -> str:
    """Markdown of the list itself: the records (or their containers) without hidden content, navigation or footers."""
    from omniscrape.content.page import page_markdown

    if any(p.tag in ("body", "html") for p in group.parents):      # cards straight under <body>: only the cards
        nodes = [el for rec in group.records for el in rec]
    else:
        nodes = [p for p in group.parents if not any(a in group.parents for a in p.iterancestors())]
    body = "\n\n".join(m for m in (page_markdown(n, page_url, links=True, images=False) for n in nodes) if m.strip())
    return f"# {title}\n\n{body}" if title and body and not body.lstrip().startswith("# ") else body


def _choose_fit(root: Any, page_url: str, title: str, main_md: Union[str, Callable[[], str]], page_md: str,
                content_type: str, groups: Optional[list[Any]] = None) -> tuple[str, str]:
    """(fit_markdown, method). ``"main"``: the main content. ``"listing"``: the list's records, on a listing page.
    ``"main+listing"``: a substantial article or description followed by the list (related stories, similar products).
    ``"page"``: the whole page, when main-content extraction kept almost none of a long page. Never near-empty."""
    page_chars = _text_chars(page_md)
    if content_type == "listing":
        if groups is None:
            from omniscrape.parsers.density import DensityAnalyzer

            groups = DensityAnalyzer(root=root).detect_record_groups()
        listing_md = _listing_markdown(groups[0], page_url, title) if groups else ""
        if listing_md and _text_chars(listing_md) >= _FIT_FLOOR * page_chars:
            if callable(main_md) and page_chars - _text_chars(listing_md) < _MAIN_KEEP:
                return listing_md, "listing"     # too little text outside the list for a separate article: skip the extraction
            main_md = main_md() if callable(main_md) else main_md
            main_chars = _text_chars(main_md)
            titles = _record_titles(groups[0])
            main_words = " ".join(_WORD_RE.findall(main_md.casefold()))
            in_main = sum(t in main_words for t in titles) / len(titles) if titles else 1.0
            if main_chars >= _MAIN_KEEP and in_main < 0.5:
                return f"{main_md}\n\n{_LEADING_HEADING.sub('', listing_md, count=1)}", "main+listing"
            return listing_md, "listing"
    main_md = main_md() if callable(main_md) else main_md
    main_chars = _text_chars(main_md)
    if page_chars > _MIN_PAGE_CHARS and main_chars < _MAIN_KEEP and main_chars < _MAIN_SHARE * page_chars:
        return _drop_images(page_md), "page"
    if main_chars > 1.2 * page_chars + 40:
        # the main extract holds text the page without its chrome does not: it kept a footer or a menu (a short page
        # whose real content is a list it threw away), so the page itself is the better answer
        return _drop_images(page_md), "page"
    return main_md, "main"


def build_scrape_result(fetch_res: FetchResult, url: Optional[str] = None) -> ScrapeResult:
    """Turn a FetchResult into a ScrapeResult (no network access)."""
    from omniscrape.content.markdown import fit_markdown
    from omniscrape.content.page import page_markdown
    from omniscrape.extract.entities import (
        ARTICLE_MARKUP_TYPES,
        article_before_cards,
        detect_content_type,
        extract_entities,
        product_markup_count,
    )
    from omniscrape.extract.listings import extract_listings
    from omniscrape.parsers.density import DensityAnalyzer
    from omniscrape.parsers.selector import Selector
    from omniscrape.parsers.semantic import SemanticExtractor
    from omniscrape.parsers.structured import find_items

    page_url = fetch_res.url or url or ""
    html = fetch_res.html
    selector = Selector(html)  # the page is parsed once; every extractor below shares this tree
    semantic = SemanticExtractor(html, url=page_url, root=selector.root)

    title_el = selector.css("title")
    title = title_el[0].text if title_el else ""
    if not title:
        title = semantic.extract_opengraph().get("og:title", "")
    title = " ".join(str(title).split())  # <title> often spans lines and indentation in the HTML source

    links: list[str] = []
    seen: set[str] = set()
    for el in selector.css("a[href]"):
        href = (el.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        absolute = urljoin(page_url, href)
        if absolute not in seen:
            seen.add(absolute)
            links.append(absolute)

    # The page's lists are scanned once and shared: listing detection, the product DOM fallback decision and fit_markdown
    # all need them (on a page of hundreds of cards each scan, and the product fallback, is the slow part).
    groups = DensityAnalyzer(root=selector.root).detect_record_groups()
    found = [c for c in extract_listings(selector.root, page_url, groups=groups) if c.get("url") and (c.get("price") or c.get("image"))]
    cards, priced = len(found), sum(1 for c in found if c.get("price"))
    entities = extract_entities(selector.root, page_url, semantic.structured)
    # With 8+ cards detect_content_type never reads the product or the article (structured data is checked first and
    # ignores them, then the card count returns "listing"), so the early type is the final type and the drop rules below
    # say exactly which guesses would survive: run only those (the product guess walks the page for every price).
    early_type = None
    if cards >= 8 and not (groups and article_before_cards(selector.root, groups[0], cards, priced)):
        early_type = detect_content_type(selector.root, page_url, semantic.structured, entities=entities,
                                         product=None, article=None, cards=cards, groups=groups, priced_cards=priced)
    keep_product = early_type is None or early_type == "product" or (
        product_markup_count(semantic.structured) == 1 and early_type != "listing")
    keep_article = early_type is None or early_type not in ("product", "listing") or bool(
        find_items(semantic.structured, set(ARTICLE_MARKUP_TYPES)))
    all_structured = semantic.extract_all(dom_fallback=keep_product, article=keep_article)
    product, article = all_structured["product"], all_structured["article"]
    content_type = early_type or detect_content_type(selector.root, page_url, semantic.structured, entities=entities,
                                                     product=product, article=article, cards=cards, groups=groups,
                                                     priced_cards=priced)
    # The heuristic extractors always find *something*; only report what fits the page. A title-only "product"
    # on a news article, or one card's price on a category page, is a false positive, not data.
    # Markup is trusted over the guess: one marked-up Product keeps the product (several mean a card grid), and
    # Article/NewsArticle/BlogPosting markup keeps the article (e.g. a product review article).
    single_product_markup = product_markup_count(semantic.structured) == 1 and content_type != "listing"
    if content_type != "product" and not single_product_markup:
        product = None
    if content_type in ("product", "listing") and not find_items(semantic.structured, set(ARTICLE_MARKUP_TYPES)):
        article = None
    all_structured["product"], all_structured["article"] = product, article
    # markdown = the whole page without navigation chrome; fit_markdown = what the page is about, never near-empty
    page_md = page_markdown(selector.root, page_url)
    def main_md_fn() -> str:
        return fit_markdown(selector.root, page_url, main=semantic.main)

    fit, fit_method = _choose_fit(selector.root, page_url, title or semantic.main.title, main_md_fn, page_md, content_type, groups)
    metadata = {**semantic.metadata, "fit_method": fit_method}
    if fetch_res.warnings:
        metadata["warnings"] = list(fetch_res.warnings)
    if fetch_res.block_reason:
        metadata["block_reason"] = fetch_res.block_reason
    scraped = ScrapeResult(
        url=url or page_url,
        status_code=fetch_res.status_code,
        title=title,
        html=html,
        markdown=page_md,
        fit_markdown=fit,
        metadata=metadata,
        structured_data=all_structured,
        product=product,
        article=article,
        content_type=content_type,
        entities=entities,
        links=links[:100],
        latency_ms=fetch_res.latency_ms,
        fetcher_tier=fetch_res.fetcher_tier,
    )
    scraped._final_url = fetch_res.url or None
    return scraped
