"""Bytes moved by one request, for proxies paid per GB.

``ProxyPoolManager.metered(proxy)`` opens a meter around a fetch and the built-in fetchers add to it what they transfer; a
custom fetcher may do the same through ``current_meter()``. Without an open meter nothing is measured.

* ``counted``: libcurl's own counters (tier 1): the request headers and body, the response headers, and the body as it
  arrived (still compressed), for every redirect hop. A redirect's body is taken from its ``Content-Length``.
* ``estimated``: what a browser reports for each finished request of the page (tiers 2 and 3), and what httpx reports.

Never counted: TLS handshakes and record overhead (some KB for every new HTTPS connection), TCP/IP packet headers, the
``CONNECT`` request that opens a tunnel, DNS; requests that were cancelled
(``asyncio.wait_for`` around a fetch) and failed httpx requests, and what a timed-out one received last;
in a browser also requests that did not finish (cut off by the page closing
or a timeout), WebSockets, popups and service workers. A proxy provider's meter therefore reads higher than this one.
"""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator, Optional

_SIZES_TIMEOUT_S = 10.0
_SIZE_KEYS = ("requestHeadersSize", "requestBodySize", "responseHeadersSize", "responseBodySize")


@dataclass
class ByteMeter:
    counted: int = 0
    estimated: int = 0


_CURRENT: ContextVar[Optional[ByteMeter]] = ContextVar("omniscrape_byte_meter", default=None)


def current_meter() -> Optional[ByteMeter]:
    return _CURRENT.get()


@contextmanager
def metering() -> Iterator[ByteMeter]:
    meter = ByteMeter()
    token = _CURRENT.set(meter)
    try:
        yield meter
    finally:
        _CURRENT.reset(token)


def header_bytes(headers: Any) -> int:
    """The size of headers as HTTP/1.1 writes them (``name: value``, CR LF)."""
    try:
        return sum(len(str(name)) + len(str(value)) + 4 for name, value in headers.items())
    except Exception:
        return 0


class PageTally:
    """Adds the sizes of a Playwright page's finished requests (every one of them, not only the document) to a meter."""

    def __init__(self, page: Any, meter: ByteMeter):
        self.page = page
        self.meter = meter
        self.requests: list[Any] = []
        page.on("requestfinished", self._add)

    def _add(self, request: Any) -> None:
        self.requests.append(request)

    async def finish(self) -> None:
        """Call before the page is closed or reused. Never raises: an unreadable size is left out."""
        try:
            self.page.remove_listener("requestfinished", self._add)
            sizes = await asyncio.wait_for(
                asyncio.gather(*(request.sizes() for request in self.requests), return_exceptions=True), _SIZES_TIMEOUT_S)
        except Exception:
            return
        for size in sizes:
            if isinstance(size, dict):
                self.meter.estimated += sum(max(0, int(size.get(key) or 0)) for key in _SIZE_KEYS)
