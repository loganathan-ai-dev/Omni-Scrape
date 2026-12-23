"""Sitemap parsing (urlset, sitemap index, plain text, gzip) and fast site mapping (like Firecrawl's /map)."""

import asyncio
import re
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlsplit

import lxml.etree

from omniscrape.crawler.links import LinkExtractor
from omniscrape.crawler.robots import RobotsCache
from omniscrape.crawler.throttle import DomainThrottle
from omniscrape.crawler.urls import canonicalize, origin
from omniscrape.observability.logging import get_logger
from omniscrape.observability.suppress import suppress_defense_monitoring

logger = get_logger("omniscrape.crawler.sitemap")

GZIP_MAGIC = b"\x1f\x8b"
MAX_SITEMAP_BYTES = 50 * 1024 * 1024    # the sitemap protocol's own limit for an uncompressed file
MAX_SITEMAP_FILES = 1000                # sitemap files read by one call
MAX_SITEMAP_DEPTH = 3


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    lastmod: Optional[str] = None       # as written in the sitemap (W3C date or date-time)


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_sitemap(text: str) -> tuple[list[SitemapEntry], list[str]]:
    """Return (page entries, child sitemap URLs) of an XML or plain-text sitemap. Tolerates missing namespaces and minor
    XML errors."""
    text = (text or "").lstrip("\ufeff \t\r\n")
    if text.startswith(("http://", "https://")):        # a text sitemap: one URL per line
        lines = (line.strip() for line in text.splitlines())
        return [SitemapEntry(line) for line in lines
                if line.startswith(("http://", "https://")) and not any(c in line for c in "<> \t")], []
    if "<" not in text[:500]:
        return [], []
    try:
        parser = lxml.etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True)
        root = lxml.etree.fromstring(text.encode("utf-8"), parser=parser)
    except (lxml.etree.XMLSyntaxError, ValueError):
        return [], []
    if root is None:
        return [], []
    pages, children = [], []
    for el in root.iter():
        if _local(el.tag) != "loc" or not (el.text or "").strip():
            continue
        parent = el.getparent()
        # only the page's own address: an extension has its own <loc> (image:image > image:loc)
        kind = None if parent is None else _local(parent.tag)
        if kind == "sitemap" or (parent is root and kind == "sitemapindex"):
            children.append(el.text.strip())
        elif kind == "url" or parent is root:                       # directly under the root: a malformed file
            lastmod = next(((c.text or "").strip() or None for c in parent if _local(c.tag) == "lastmod"), None)
            pages.append(SitemapEntry(el.text.strip(), lastmod))
    return pages, children


def parse_sitemap_xml(text: str) -> tuple[list[str], list[str]]:
    """Return (page_urls, child_sitemap_urls)."""
    pages, children = parse_sitemap(text)
    return [entry.url for entry in pages], children


def gunzip_bounded(data: bytes, limit: int = MAX_SITEMAP_BYTES) -> bytes:
    """Decompress gzip ``data``; ``ValueError`` if it is broken or would grow beyond ``limit`` bytes (a zip bomb)."""
    out = bytearray()
    while data.startswith(GZIP_MAGIC):                  # a gzip file may hold several members
        decoder = zlib.decompressobj(wbits=31)
        try:
            out += decoder.decompress(data, limit - len(out) + 1)
        except zlib.error as exc:
            raise ValueError(f"broken gzip data: {exc}") from exc
        if len(out) > limit:
            raise ValueError(f"decompresses to more than {limit} bytes")
        if not decoder.eof:
            raise ValueError("truncated gzip data")
        data = decoder.unused_data
    return bytes(out)


def _sitemap_text(result: Any, max_bytes: int) -> str:
    """The text of a fetched sitemap. A gzip file is decompressed from the raw body and read as UTF-8; anything else is the
    text the fetcher decoded, so the HTTP charset is respected."""
    body = getattr(result, "_body", None)
    if body is not None and body.startswith(GZIP_MAGIC):
        return gunzip_bounded(body, max_bytes).decode("utf-8-sig", errors="replace")
    html: str = result.html or ""
    if body is None and html.startswith("\x1f"):
        raise ValueError("gzip file from a fetcher that does not keep the raw body")
    return html


async def sitemap_entries(client: Any, sitemap_url: str, limit: int = 50_000, *, concurrency: int = 4,
                          throttle: Optional[DomainThrottle] = None, max_bytes: int = MAX_SITEMAP_BYTES,
                          accept: Optional[Callable[[str], bool]] = None) -> list[SitemapEntry]:
    """The pages of a sitemap (following sitemap indexes), with their ``lastmod``.

    Child sitemaps are fetched ``concurrency`` at a time; with a ``throttle`` each fetch also obeys that domain's
    concurrency, delay and pause. Results keep the order of the index. Only URLs that ``accept`` allows are returned and
    counted against ``limit``."""
    slots = asyncio.Semaphore(max(1, concurrency))
    visited: set[str] = set()
    capped = False

    async def load(url: str) -> tuple[list[SitemapEntry], list[str]]:
        domain = urlsplit(url).netloc.lower()
        async with slots:
            if throttle is not None:
                await throttle.acquire(domain)
            try:
                with suppress_defense_monitoring():
                    result = await client.fetch(url, tier=1, keep_body=True)
                if not 200 <= result.status_code < 300:
                    return [], []
                return parse_sitemap(_sitemap_text(result, max_bytes))
            except ValueError as exc:
                logger.warning(f"sitemap {url} skipped: {exc}")
            except TypeError as exc:        # a client that does not take the arguments: not just a missing sitemap
                logger.error(f"sitemap fetch failed {url}: {exc}")
            except Exception as exc:
                logger.debug(f"sitemap fetch failed {url}: {exc}")
            finally:
                if throttle is not None:
                    throttle.release(domain)
        return [], []

    async def walk(url: str, wanted: int, depth: int) -> list[SitemapEntry]:
        nonlocal capped
        if depth > MAX_SITEMAP_DEPTH or url in visited:
            return []
        if depth and len(visited) > MAX_SITEMAP_FILES:          # ``visited`` holds the root as well
            if not capped:
                capped = True
                logger.warning(f"{sitemap_url} lists more than {MAX_SITEMAP_FILES} child sitemaps; the rest are skipped")
            return []
        visited.add(url)
        pages, children = await load(url)
        if accept is not None:
            pages = [entry for entry in pages if accept(entry.url)]
        urls = [urljoin(url, child) for child in children]
        step = max(1, concurrency)
        for start in range(0, len(urls), step):
            if len(pages) >= wanted:
                break
            batch = await asyncio.gather(*(walk(u, wanted - len(pages), depth + 1) for u in urls[start:start + step]))
            for found in batch:
                pages.extend(found)
        return pages[:wanted]

    return await walk(sitemap_url, limit, 0)


async def sitemap_urls(client: Any, sitemap_url: str, limit: int = 50_000, *, concurrency: int = 4,
                       throttle: Optional[DomainThrottle] = None) -> list[str]:
    return [e.url for e in await sitemap_entries(client, sitemap_url, limit, concurrency=concurrency, throttle=throttle)]


def _relevance(url: str, terms: list[str]) -> float:
    text = re.sub(r"[^a-z0-9]+", " ", url.lower())
    return sum(text.count(t) for t in terms) / (1 + len(urlsplit(url).path.split("/")) * 0.05)


async def map_site(url: str, client: Optional[Any] = None, limit: int = 5000, search: Optional[str] = None,
                   include_subdomains: bool = False, obey_robots: bool = True, use_sitemaps: bool = True) -> list[str]:
    """Discover a site's URLs quickly: robots.txt sitemaps, /sitemap.xml and links on the start page.

    With ``search``, results are ordered by how well the URL matches the search terms.
    """
    from omniscrape.client import OmniClient
    from omniscrape.parsers.selector import Selector

    owns = client is None
    client = client or OmniClient(retries=1, retry_delay=0.5)
    base = origin(url)
    host = (urlsplit(url).hostname or "").lower()
    found: dict[str, None] = {}
    try:
        robots = RobotsCache(client)
        rules = await robots.rules_for(url) if obey_robots else None
        if use_sitemaps:
            delay = rules.crawl_delay(robots.user_agent) if rules else None
            throttle = None
            if delay:                                   # child sitemaps one at a time, spaced as robots.txt asks
                throttle = DomainThrottle(1, delay)
            candidates = (rules.sitemaps() if rules else []) or [f"{base}/sitemap.xml", f"{base}/sitemap_index.xml"]
            for sm in candidates:
                for u in await sitemap_urls(client, urljoin(base + "/", sm), limit, throttle=throttle):
                    found.setdefault(canonicalize(u))
                if found:
                    break
        try:
            res = await client.fetch(url, tier=1)
            if 200 <= res.status_code < 300:
                for u in LinkExtractor().extract(Selector(res.html), res.url):
                    found.setdefault(u)
        except Exception as exc:
            logger.debug(f"start page fetch failed {url}: {exc}")
    finally:
        if owns:
            await client.close()

    def in_scope(u: str) -> bool:
        h = (urlsplit(u).hostname or "").lower()
        return h == host or (include_subdomains and h.endswith("." + host.removeprefix("www.")))

    urls = [u for u in found if in_scope(u)]
    if obey_robots and rules is not None:
        urls = [u for u in urls if rules.allowed(robots.user_agent, u)]
    if search:
        terms = [t for t in re.split(r"\W+", search.lower()) if t]
        urls.sort(key=lambda u: -_relevance(u, terms))
    return urls[:limit]
