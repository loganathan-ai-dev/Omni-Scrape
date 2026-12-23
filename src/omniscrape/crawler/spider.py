"""Spider and Request definitions."""

import json as _json
from collections.abc import Iterable, Mapping
from typing import Any, AsyncIterator, Callable, Optional, Union
from urllib.parse import urlencode

from omniscrape.crawler.links import Link
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult
from omniscrape.parsers.selector import Selector


class Request:
    """A URL to crawl, with its callback, priority and crawl depth.

    ``meta`` is persisted with the request and handed back to the callback as ``response.meta``.
    ``session`` names one of the spider's :attr:`Spider.sessions` (e.g. ``"browser"``) to fetch this request with.

    ``data`` (a form dict / list of pairs, ``str`` or ``bytes``) or ``json`` (any JSON value) is the request body; the
    method then defaults to ``POST``. The body is persisted with the request and is part of its fingerprint, so the same URL
    with two bodies is two requests. Bodies are sent by the HTTP fetchers only, never by a browser tier.

    A ``url`` that came from ``LinkExtractor`` carries the text of its link; a focused crawl ranks by it (see
    ``omniscrape.crawler.scoring``). ``priority`` always beats the focus score.

    ``depth`` is normally left unset: a request yielded by a callback is one deeper than its page. A given value
    (``0`` included) is kept.
    """

    def __init__(
        self,
        url: str,
        callback: Optional[Callable[..., Any]] = None,
        method: Optional[str] = None,
        headers: Optional[dict[str, str]] = None,
        meta: Optional[dict[str, Any]] = None,
        priority: int = 0,
        depth: Optional[int] = None,
        dont_filter: bool = False,
        tier: Optional[Union[int, str]] = None,
        session: Optional[str] = None,
        data: Any = None,
        json: Any = None,
    ):
        if data is not None and json is not None:
            raise ConfigError("a Request takes data= or json=, not both")
        self._link_text = ""                    # not in ``meta``: that is the caller's, and is saved and handed back
        self._score = 0.0                       # the focus score, set by the engine when it queues the request
        if isinstance(url, Link):
            self._link_text, url = url.text, str(url)
        self.url = url
        self.callback = callback
        self.callback_name: Optional[str] = getattr(callback, "__name__", None) if callback else None
        if (isinstance(data, Iterable) and not isinstance(data, (str, bytes, bytearray, Mapping, list))
                and not hasattr(data, "read")):
            data = list(data)           # an iterator would be used up by the fingerprint before the request is sent
        self.method = method or ("POST" if data is not None or json is not None else "GET")
        self.data = data
        self.json = json
        self.headers = headers or {}
        self.meta = meta or {}
        self.priority = priority
        self.depth = depth or 0
        self._depth_given = depth is not None
        self.dont_filter = dont_filter
        self.tier = tier  # override the engine's fetch tier/engine for this request
        self.session = session

    def fingerprint(self) -> str:
        from omniscrape.crawler.urls import fingerprint

        return fingerprint(self.url, self.method, self.body_bytes())

    def body_bytes(self) -> Optional[bytes]:
        """The body in a stable form for the fingerprint (key order does not matter); ``None`` without a body."""
        try:
            if self.json is not None:
                return b"json:" + _json.dumps(self.json, sort_keys=True, separators=(",", ":")).encode()
            if self.data is None:
                return None
            if isinstance(self.data, bytes):
                return b"raw:" + self.data
            if isinstance(self.data, str):
                return b"raw:" + self.data.encode()
            pairs = self.data.items() if isinstance(self.data, dict) else self.data
            return b"form:" + urlencode(sorted(pairs, key=lambda kv: str(kv[0])), doseq=True).encode()
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"unsupported request body for {self.url}: {exc}") from exc

    def _callback_key(self) -> Optional[str]:
        """Which callback will parse this request, for de-duplication on the final URL; ``None`` when that cannot be told
        apart from other callbacks (a lambda, a ``partial``)."""
        if self.callback_name:
            return None if self.callback_name == "<lambda>" else self.callback_name
        return None if self.callback else "parse"

    def __repr__(self) -> str:
        return f"<Request {self.method} {self.url} depth={self.depth} priority={self.priority}>"


class Spider:
    """Base class for crawlers. Override ``parse`` to yield items (dicts/models) and Requests.

    Multi-session crawls: declare named fetch configurations in ``sessions`` and pick one per request, so one
    spider can mix fast HTTP pages with browser-rendered ones (or different browser identities / proxies)::

        class Shop(Spider):
            sessions = {
                "http": {"tier": 1, "impersonate": "chrome"},
                "browser": {"tier": 2, "wait_for": ".price"},
                "mobile": {"tier": 1, "impersonate": "safari_ios", "proxy": "http://p:8080"},
            }
            default_session = "http"

            async def parse(self, response, selector):
                for href in selector.css("a.product::attr(href)").getall():
                    yield Request(href, session="browser")   # relative URLs are resolved by the engine

    Each session is a dict of ``OmniClient.fetch`` options: ``tier``, ``headers``, ``proxy``, ``timeout``,
    (``allow_stealth`` is deprecated and ignored) and any fetcher option (``impersonate``, ``http_version``, ``wait_for``, ``actions``, ...).
    """

    name: str = "base_spider"
    start_urls: list[str] = []
    allowed_domains: list[str] = []   # empty = no domain restriction
    concurrency: int = 10
    max_depth: Optional[int] = None
    sessions: dict[str, dict[str, Any]] = {}
    default_session: Optional[str] = None

    async def start_requests(self) -> AsyncIterator[Request]:
        for url in self.start_urls:
            yield Request(url=url)

    async def parse(self, response: FetchResult, selector: Selector) -> AsyncIterator[Union[Request, dict, Any]]:
        """Override to parse a response and yield Requests or items."""
        if False:
            yield None

    async def on_error(self, request: Request, error: Exception) -> None:
        pass
