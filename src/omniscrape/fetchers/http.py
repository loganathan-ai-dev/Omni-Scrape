"""Tier 1: High-speed HTTP/2 (and optional HTTP/3) fetcher with browser TLS fingerprints (curl_cffi).

Each request impersonates a real browser end to end: TLS/JA3 and HTTP/2 fingerprints *and* the matching
User-Agent and client-hint headers come from the same curl_cffi profile, so they never contradict each other.
Pass several profiles to rotate between them (sticky per domain by default).
"""

import http.cookiejar
import itertools
import re
import time
import zlib
from typing import Any, Optional, Sequence, Union, cast
from urllib.parse import urlsplit

from curl_cffi.requests import AsyncSession, Cookies

from omniscrape.classifier.detector import diagnose_fetched, seal_fetched
from omniscrape.exceptions import (
    ConnectionTimeoutError,
    DNSResolutionError,
    NetworkError,
    SSLHandshakeError,
)
from omniscrape.fetchers.base import DEFAULT_USER_AGENT, BaseFetcher, keep_raw_body
from omniscrape.fetchers.cookies import _is_ip, parse_set_cookies
from omniscrape.fetchers.meter import ByteMeter, current_meter, header_bytes
from omniscrape.fetchers.proxy import parse_proxy, scrub_exception
from omniscrape.fetchers.state import _cookie_scope
from omniscrape.models import FetchResult
from omniscrape.observability.metrics import global_metrics

# Browser families curl_cffi can impersonate; each alias tracks the newest version of that browser it ships.
BROWSER_PROFILES = ("chrome", "edge", "safari", "firefox", "chrome_android", "safari_ios")
_HTTP_VERSIONS = {"1": "v1", "1.1": "v1", "http1": "v1", "v1": "v1", "2": "v2", "h2": "v2", "http2": "v2", "v2": "v2",
                  "3": "v3", "h3": "v3", "http3": "v3", "v3": "v3", "3only": "v3only", "v3only": "v3only"}

# Extra headers sent on top of the impersonated browser's own headers (curl_cffi supplies User-Agent,
# Accept, Sec-Ch-Ua, Sec-Fetch-* to match each profile). ``NAVIGATION_HEADERS`` is the Chrome-style superset that
# ``navigation_headers=True`` draws from; ``navigation_headers_for(profile)`` trims it to what each profile really sends.
BASE_HEADERS = {"Accept-Language": "en-US,en;q=0.9"}
NAVIGATION_HEADERS = {
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "cross-site",
    "Sec-Fetch-User": "?1",
}


def navigation_headers_for(profile: str) -> dict[str, str]:
    """The headers ``navigation_headers=True`` adds for a curl_cffi ``profile`` (a click from a Google result page).

    Always ``Referer: https://www.google.com/``. The ``Sec-Fetch-*`` / ``Upgrade-Insecure-Requests`` values are overridden
    only for headers that profile's own request already carries, in its own spelling, so the set never grows beyond what
    the real browser sends: Chrome, Edge and Firefox send all five (``Sec-Fetch-Site`` becomes ``cross-site``). Safari
    sends ``sec-fetch-dest/mode/site`` and neither ``Sec-Fetch-User`` nor ``Upgrade-Insecure-Requests`` (iOS Safari's own
    ``upgrade-insecure-requests`` is left as it is); the spelling follows the version curl_cffi impersonates (measured):
    Safari 18 and later (and the ``safari`` / ``safari_ios`` aliases) lowercase, Safari 17 capitalised, Safari 15 none at
    all. An unrecognised profile gets the ``Referer`` only.
    """
    base = {"Accept-Language": NAVIGATION_HEADERS["Accept-Language"], "Referer": NAVIGATION_HEADERS["Referer"]}
    name = profile.lower()
    if name.startswith(("chrome", "edge", "firefox")):
        names: tuple[str, ...] = ("Upgrade-Insecure-Requests", "Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site", "Sec-Fetch-User")
        return {**base, **{n: NAVIGATION_HEADERS[n] for n in names}}
    if name.startswith("safari"):
        major = _safari_major(name)
        if major is not None and major < 16:
            return base                                   # Safari 15 predates Sec-Fetch-*: its request carries none
        fetch_names = ("Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site")
        lower = major is None or major >= 18
        return {**base, **{(n.lower() if lower else n): NAVIGATION_HEADERS[n] for n in fetch_names}}
    return base


def _safari_major(name: str) -> Optional[int]:
    """The Safari major version of a curl_cffi profile name (``safari17_0`` / ``safari170`` / ``safari172_ios`` -> 17), or
    ``None`` for the unversioned aliases (``safari``, ``safari_ios``: the newest)."""
    match = re.match(r"safari(\d+)", name)
    return int(match.group(1)[:2]) if match else None


def _set_cookie_lines(headers: Any) -> list[str]:
    """Every ``Set-Cookie`` line of a curl_cffi response (``dict(headers)`` would keep only one)."""
    try:
        return [str(v) for v in headers.get_list("set-cookie")]
    except Exception:
        return []


def _add_transfer(meter: ByteMeter, resp: Any, method: str) -> None:
    """What one curl_cffi request (redirects included) moved, from libcurl's counters: see ``fetchers.meter``."""
    if resp is None:                                  # it failed before curl could say anything
        return
    sizes = [getattr(resp, name, None) for name in ("request_size", "header_size", "download_size")]
    if not all(isinstance(size, int) for size in sizes):                  # a curl_cffi without the counters
        meter.estimated += len(getattr(resp, "content", b"") or b"") + header_bytes(getattr(resp, "headers", None))
        return
    total = sum(sizes)                                 # type: ignore[arg-type]
    if method != "HEAD":
        for hop in getattr(resp, "history", None) or ():      # libcurl's body counter restarts at every redirect
            length = str(hop.headers.get("content-length") or "")
            total += int(length) if length.isdigit() else 0
    meter.counted += total


def _merge_headers(*layers: Optional[dict[str, str]]) -> dict[str, str]:
    """Merge header dicts; later layers win and names match case-insensitively (the winner's spelling is kept)."""
    merged: dict[str, tuple[str, str]] = {}
    for layer in layers:
        for key, value in (layer or {}).items():
            merged[key.lower()] = (key, value)
    return dict(merged.values())


# Legacy fixed Chrome 124 header set, kept for callers that import it; no longer sent by default.
DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "User-Agent": DEFAULT_USER_AGENT,
}


def wrap_network_error(tier: int, url: str, exc: Exception) -> NetworkError:
    """Map a transport exception to the OmniScrape error taxonomy."""
    msg = str(exc)
    low = msg.lower()
    if "timeout" in low or "timed out" in low:
        return ConnectionTimeoutError(f"Tier {tier} timeout for {url}: {msg}")
    if "resolve" in low or "getaddrinfo" in low or "name or service" in low:
        return DNSResolutionError(f"Tier {tier} DNS failure for {url}: {msg}")
    if "ssl" in low or "certificate" in low or "tls" in low:
        return SSLHandshakeError(f"Tier {tier} TLS failure for {url}: {msg}")
    return NetworkError(f"Tier {tier} network error for {url}: {msg}")


def _curl_http_version(name: Optional[str]) -> Any:
    """curl_cffi's ``CurlHttpVersion`` constant for a normalised name. Passing the enum (rather than the "v3"
    string, which only curl_cffi >= 0.11.4 accepts) works on every supported curl_cffi version."""
    if name is None:
        return None
    from curl_cffi.const import CurlHttpVersion

    member = {"v1": "V1_1", "v2": "V2_0", "v3": "V3", "v3only": "V3ONLY"}[name]
    if not hasattr(CurlHttpVersion, member):
        raise ValueError(f"http_version {name!r} needs a newer curl_cffi (pip install -U curl_cffi)")
    return getattr(CurlHttpVersion, member)


def normalize_http_version(value: Any) -> Optional[str]:
    """``3`` / ``"h3"`` / ``"http3"`` -> ``"v3"`` (curl_cffi's spelling); ``None`` keeps the default (HTTP/2)."""
    if value is None or value == "":
        return None
    key = str(value).strip().lower()
    if key not in _HTTP_VERSIONS:
        raise ValueError(f"unknown http_version {value!r}; use 1.1, 2, 3 or 3only")
    return _HTTP_VERSIONS[key]


def _jar_cookie(name: str, value: str, domain: str, host_only: bool, path: str, secure: bool) -> http.cookiejar.Cookie:
    """One cookie with an exact scope. ``domain`` has no leading dot; a domain cookie (``host_only=False``) gets one."""
    shown = domain if host_only else "." + domain
    return http.cookiejar.Cookie(0, name, value, None, False, shown, not host_only, shown.startswith("."), path, True, secure,
                                 None, True, None, None, {})


def request_cookie_jar(url: str, cookies: Optional[dict[str, str]], state_cookies: Optional[list[dict[str, Any]]]) -> Cookies:
    """The cookies of one tier-1 request as a curl_cffi jar that keeps every cookie's real scope on every redirect hop.

    A plain ``name -> value`` dict makes libcurl treat each cookie as host-only, path ``/`` and not ``Secure`` and send it on
    every same-host hop (a ``Secure`` cookie over a redirect to ``http://``, a ``/account`` cookie to ``/other``); a dict
    cookie for a dotless host such as ``localhost`` was never sent at all. ``state_cookies`` (whole cookie dicts from a saved
    session state) are added with their own ``domain`` / ``path`` / ``Secure``, so the HTTP client applies the usual rules to
    each hop. ``cookies`` (the caller's) are host-only for the request host, path ``/``, not ``Secure``, and win a name
    clash with a state cookie. (``Cookies.set`` is not used: it forces ``domain_specified=True``.)"""
    jar = Cookies()
    host = (urlsplit(url).hostname or "").lower()
    mine = cookies or {}
    for cookie in state_cookies or ():
        name = cookie.get("name")
        if not isinstance(name, str) or name in mine or not isinstance(cookie.get("value"), str):
            continue
        domain, host_only, path = _cookie_scope(cookie)
        if domain:
            host_only = host_only or _is_ip(domain)
            jar.jar.set_cookie(_jar_cookie(name, cookie["value"], domain, host_only, path, bool(cookie.get("secure"))))
    if host:
        for name, value in mine.items():
            jar.jar.set_cookie(_jar_cookie(str(name), str(value), host, True, "/", False))
    return jar


class FastFetcher(BaseFetcher):
    """Tier 1: curl_cffi fetcher with browser impersonation, profile rotation and connection reuse.

    ``impersonate`` is one curl_cffi profile (``"chrome"``, ``"safari"``, ``"firefox"``, ``"edge"``,
    ``"chrome_android"``, ``"safari_ios"`` or a pinned version such as ``"chrome131"``) or a list of them.
    With a list, ``rotate="domain"`` (default) gives each host one stable browser identity and
    ``rotate="request"`` cycles through the list on every request. ``http_version="3"`` enables HTTP/3.
    Per request, ``fetch(url, impersonate="safari", http_version="3")`` overrides both.
    """

    tier = 1

    def __init__(
        self,
        impersonate: Union[str, Sequence[str]] = "chrome",
        max_connections: int = 25,
        default_headers: Optional[dict[str, str]] = None,
        verify: bool = True,
        rotate: str = "domain",
        http_version: Any = None,
        stateless: bool = False,
        navigation_headers: bool = False,
    ):
        profiles = [impersonate] if isinstance(impersonate, str) else [p for p in impersonate if p]
        if not profiles:
            raise ValueError("impersonate needs at least one browser profile")
        if rotate not in ("domain", "request"):
            raise ValueError("rotate must be 'domain' or 'request'")
        self.profiles = profiles
        self.impersonate = profiles[0]
        self.rotate = rotate
        self.http_version = normalize_http_version(http_version)
        self.max_connections = max_connections
        self.default_headers = dict(BASE_HEADERS if default_headers is None else default_headers)
        self.verify = verify
        self.stateless = stateless
        self.navigation_headers = navigation_headers
        self._cycle = itertools.cycle(profiles)
        self._session: Optional[AsyncSession] = None

    def profile_for(self, url: str) -> str:
        """The browser profile this fetcher uses for ``url``."""
        if len(self.profiles) == 1:
            return self.profiles[0]
        if self.rotate == "request":
            return next(self._cycle)
        host = (urlsplit(url).hostname or "").lower()
        return self.profiles[zlib.crc32(host.encode()) % len(self.profiles)]

    async def _get_session(self) -> AsyncSession:
        if self._session is None:
            self._session = AsyncSession(
                impersonate=self.impersonate,
                headers=self.default_headers,
                max_clients=self.max_connections,
                verify=self.verify,
            )
        return self._session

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
        proxy = parse_proxy(proxy) if proxy else None
        session = await self._get_session()
        profile = kwargs.pop("impersonate", None) or self.profile_for(url)
        http_version = normalize_http_version(kwargs.pop("http_version", None)) or self.http_version
        use_stateless = bool(kwargs.pop("stateless", self.stateless))
        use_nav_headers = bool(kwargs.pop("navigation_headers", self.navigation_headers))
        keep_body = bool(kwargs.pop("keep_body", False))
        state_cookies = kwargs.pop("state_cookies", None)    # a saved session's cookies for this URL, with their real scope
        request_cookies: Any = request_cookie_jar(url, cookies, state_cookies) if (cookies or state_cookies) else None
        if http_version in ("v3", "v3only") and not url.lower().startswith("https://"):
            http_version = None  # HTTP/3 runs over QUIC, which is TLS-only: plain http:// keeps the default
        start_time = time.perf_counter()
        if use_nav_headers and method.upper() == "GET":
            req_headers = _merge_headers(navigation_headers_for(profile), self.default_headers, headers)
        elif headers:
            req_headers = dict(self.default_headers)
            req_headers.update(headers)
        else:
            req_headers = None

        meter = current_meter()
        try:
            resp = await session.request(
                method=method.upper(),
                url=url,
                headers=req_headers,
                cookies=request_cookies,
                proxies={"all": proxy} if proxy else None,
                timeout=timeout,
                allow_redirects=follow_redirects,
                data=data,
                json=json,
                params=params,
                impersonate=cast(Any, profile),        # validated by curl_cffi at request time
                http_version=_curl_http_version(http_version),
                discard_cookies=use_stateless,
            )
        except Exception as exc:
            if meter is not None:                        # a request cut off half way moved data too
                _add_transfer(meter, getattr(exc, "response", None), method.upper())
            global_metrics.inc("fetch_tier1_errors")
            scrub_exception(exc, proxy)             # curl may quote the proxy it was given
            raise wrap_network_error(1, url, exc) from exc

        if meter is not None:
            _add_transfer(meter, resp, method.upper())
        elapsed_ms = (time.perf_counter() - start_time) * 1000
        global_metrics.inc("fetch_tier1_requests")
        global_metrics.observe_latency("fetch_tier1_latency", elapsed_ms)

        html_text = resp.text or ""
        resp_headers = dict(resp.headers)
        # The final response's own Set-Cookie lines give the cookies' real scope, and say which ones it deleted (curl_cffi
        # keeps those in ``resp.cookies`` with an empty value); a deleted cookie is neither reported nor carried on.
        jar, deleted = parse_set_cookies(_set_cookie_lines(resp.headers), str(resp.url))
        cookies = {k: v for k, v in dict(resp.cookies).items() if k not in deleted}
        verdict = diagnose_fetched(resp.status_code, resp_headers, html_text, cookies, jar)
        result = FetchResult(
            url=str(resp.url),
            status_code=resp.status_code,
            headers=resp_headers,
            html=html_text,
            cookies=cookies,
            latency_ms=round(elapsed_ms, 2),
            fetcher_tier=1,
            defense_detected=verdict.system,
            block_reason=verdict.reason,
        )
        result._cookie_jar = jar
        result._redirected = bool(getattr(resp, "redirect_count", 0))
        if keep_body:
            keep_raw_body(result, resp.content)
        seal_fetched(result, verdict)
        return result

    async def close(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None
