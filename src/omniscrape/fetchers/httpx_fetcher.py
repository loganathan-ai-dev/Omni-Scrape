"""Optional httpx-based fetcher (HTTP/1.1 + HTTP/2). Requires ``pip install httpx[http2]``."""

import time
from typing import Any, Optional

from omniscrape.classifier.detector import diagnose_fetched, seal_fetched
from omniscrape.fetchers.base import DEFAULT_USER_AGENT, BaseFetcher, LeasedCache, keep_raw_body
from omniscrape.fetchers.http import wrap_network_error
from omniscrape.fetchers.meter import ByteMeter, current_meter, header_bytes
from omniscrape.fetchers.proxy import parse_proxy, scrub_exception
from omniscrape.models import FetchResult
from omniscrape.observability.metrics import global_metrics


def _add_transfer(meter: ByteMeter, resp: Any) -> None:
    """An estimate of what one httpx request (redirects included) moved: first lines, headers and the body as it arrived.

    httpx does not say what it put on the wire (the header it adds for the proxy login is not seen here).
    """
    for hop in (*resp.history, resp):
        try:
            sent = len(hop.request.content) + header_bytes(hop.request.headers)
        except Exception:                             # a streamed request body
            sent = header_bytes(hop.request.headers)
        # "GET <url> HTTP/1.1", "HTTP/1.1 200 OK" and the two empty lines that end the headers
        lines = len(hop.request.method) + len(str(hop.request.url)) + len(hop.reason_phrase) + 31
        meter.estimated += lines + sent + header_bytes(hop.headers) + hop.num_bytes_downloaded


class HttpxFetcher(BaseFetcher):
    """Plain httpx client: no TLS impersonation, standards-compliant, good for APIs and feeds."""

    tier = 1

    def __init__(self, http2: bool = True, max_connections: int = 50, verify: bool = True,
                 default_headers: Optional[dict[str, str]] = None, max_clients: int = 32):
        """``max_clients``: httpx needs one client per proxy; at most this many are kept (least recently used closed first)."""
        self.http2 = http2
        self.max_connections = max_connections
        self.verify = verify
        self.default_headers = default_headers or {"User-Agent": DEFAULT_USER_AGENT}
        self._clients: dict[Optional[str], Any] = {}
        self._cache = LeasedCache(self._clients, max_clients, lambda client: client.aclose())

    async def _client(self, proxy: Optional[str]) -> Any:
        """The client for ``proxy``, leased from the cache (``self._cache.release(client)`` when the request is done)."""
        import httpx

        async def create() -> Any:
            try:
                import h2  # noqa: F401

                http2 = self.http2
            except ImportError:
                http2 = False
            return httpx.AsyncClient(
                http2=http2,
                proxy=proxy,
                verify=self.verify,
                headers=self.default_headers,
                limits=httpx.Limits(max_connections=self.max_connections),
            )

        return await self._cache.lease(proxy, create)

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Optional[dict[str, str]] = None,
        cookies: Optional[dict[str, str]] = None,
        proxy: Optional[str] = None,
        timeout: float = 30.0,
        follow_redirects: bool = True,
        data: Any = None,
        json: Any = None,
        params: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> FetchResult:
        keep_body = bool(kwargs.pop("keep_body", False))
        proxy = parse_proxy(proxy) if proxy else None
        try:
            client = await self._client(proxy)
        except Exception as exc:
            scrub_exception(exc, proxy)
            raise
        start = time.perf_counter()
        try:
            resp = await client.request(
                method.upper(), url, headers=headers, cookies=cookies, timeout=timeout,
                follow_redirects=follow_redirects, data=data, json=json, params=params,
            )
        except Exception as exc:
            global_metrics.inc("fetch_httpx_errors")
            scrub_exception(exc, proxy)
            raise wrap_network_error(1, url, exc) from exc
        finally:
            await self._cache.release(client)
        if (meter := current_meter()) is not None:
            _add_transfer(meter, resp)
        elapsed_ms = (time.perf_counter() - start) * 1000
        global_metrics.inc("fetch_httpx_requests")
        global_metrics.observe_latency("fetch_httpx_latency", elapsed_ms)
        resp_headers = dict(resp.headers)
        cookies = dict(resp.cookies)
        verdict = diagnose_fetched(resp.status_code, resp_headers, resp.text, cookies, None)
        result = FetchResult(
            url=str(resp.url),
            status_code=resp.status_code,
            headers=resp_headers,
            html=resp.text,
            cookies=cookies,
            latency_ms=round(elapsed_ms, 2),
            fetcher_tier=1,
            defense_detected=verdict.system,
            block_reason=verdict.reason,
        )
        result._redirected = bool(resp.history)
        if keep_body:
            keep_raw_body(result, resp.content)
        seal_fetched(result, verdict)
        return result

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._cache.clear()
