"""Ready-made spiders to run as they are or to subclass.

* ``RuleSpider``: follow and parse links by allow / deny patterns.
* ``SitemapSpider``: parse the pages a sitemap (or sitemap index, gzip, ``robots.txt``) lists.
* ``FeedSpider``: the entries of RSS and Atom feeds, optionally opening each entry's page.
* ``MarkdownSpider``: a whole site as one Markdown file (or record) per page.

They are ordinary spiders: ``CrawlEngine`` applies robots.txt, ``allowed_domains``, depth and page budgets to them. Unless you
say otherwise, a template stays on the host(s) of its start URLs (``FeedSpider``: it follows the links its feed names)::

    spider = SitemapSpider("https://example.com/sitemap.xml", allow=r"/products/", since="2026-01-01")
    stats = await CrawlEngine(spider, storage=CSVStorage("products.csv")).run()
"""

import asyncio
import hashlib
import inspect
import json
import os
import re
from collections.abc import AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable, Optional, Union
from urllib.parse import unquote, urljoin, urlsplit

import lxml.etree

from omniscrape.crawler.links import LinkExtractor, PatternLike
from omniscrape.crawler.sitemap import (
    GZIP_MAGIC,
    MAX_SITEMAP_BYTES,
    MAX_SITEMAP_DEPTH,
    MAX_SITEMAP_FILES,
    SitemapEntry,
    _sitemap_text,
    parse_sitemap,
)
from omniscrape.crawler.spider import Request, Spider
from omniscrape.crawler.urls import canonicalize
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult
from omniscrape.observability.logging import get_logger
from omniscrape.parsers.selector import Selector

logger = get_logger("omniscrape.crawler.templates")

Patterns = Union[PatternLike, Iterable[PatternLike], None]
_XML_SESSION = "_xml"       # sitemaps and feeds: HTTP, with the raw bytes (gzip, the encoding the XML declares)


def _compile(patterns: Patterns) -> list[re.Pattern[str]]:
    if patterns is None:
        return []
    if isinstance(patterns, (str, re.Pattern)):
        patterns = [patterns]
    return [re.compile(p) if isinstance(p, str) else p for p in patterns]


def _wanted(url: str, allow: list[re.Pattern[str]], deny: list[re.Pattern[str]]) -> bool:
    return (not allow or any(p.search(url) for p in allow)) and not any(p.search(url) for p in deny)


async def _outputs(output: Any) -> AsyncIterator[Any]:
    """What a callback returned: an async generator, a coroutine, an iterable, one item or nothing."""
    if inspect.isawaitable(output):
        output = await output
    if inspect.isasyncgen(output):
        async for out in output:
            yield out
    elif isinstance(output, (dict, str, Request)) or hasattr(output, "model_dump"):
        yield output
    else:
        for out in output or ():
            yield out


class _TemplateSpider(Spider):
    kind = "template"

    def __init__(self, start_urls: Union[str, Iterable[str], None] = None, *, allowed_domains: Optional[Iterable[str]] = None,
                 name: Optional[str] = None):
        urls = self.start_urls if start_urls is None else start_urls
        self.start_urls = [urls] if isinstance(urls, str) else list(urls)
        if not self.start_urls:
            raise ConfigError(f"{type(self).__name__} needs start_urls")
        hosts = [(urlsplit(u).hostname or "").lower() for u in self.start_urls]
        if not all(hosts):
            raise ConfigError(f"{type(self).__name__}: every start URL must be an absolute http(s) URL")
        if allowed_domains is not None:
            self.allowed_domains = list(allowed_domains)
        elif not self.allowed_domains:
            self.allowed_domains = self._default_domains(hosts)
        if name:
            self.name = name
        elif self.name == Spider.name:
            self.name = f"{self.kind}-" + re.sub(r"[^\w.-]+", "-", hosts[0])     # also the queue file's name

    def _default_domains(self, hosts: list[str]) -> list[str]:
        return list(dict.fromkeys(d for h in hosts for d in (h, h if h.startswith("www.") else f"www.{h}")))


# ------------------------------------------------------------------ rules
@dataclass(frozen=True)
class Rule:
    """Links matching ``allow`` (regex or list; all links when ``None``) and not ``deny``.

    ``callback`` parses those pages: a method name of the spider or a function ``(response, selector)``. ``follow``: also
    take links from those pages; by default only when there is no callback. ``restrict_css`` takes links from those parts of
    a page only. A link belongs to the first rule that matches it."""

    allow: Patterns = None
    deny: Patterns = None
    callback: Union[str, Callable[..., Any], None] = None
    follow: Optional[bool] = None
    restrict_css: Union[str, Iterable[str], None] = None
    priority: int = 0


class RuleSpider(_TemplateSpider):
    """Crawl by ``rules``::

        class Shop(RuleSpider):
            start_urls = ["https://shop.example/"]
            rules = [Rule(allow=r"/category/"), Rule(allow=r"/product/", callback="parse_product")]

            def parse_product(self, response, selector):
                yield {"url": response.url, "title": selector.css("h1::text").get()}

    Start pages are searched for links by the same rules; override ``parse_start`` to take items from them too.
    """

    kind = "rules"
    rules: Iterable[Rule] = ()

    def __init__(self, start_urls: Union[str, Iterable[str], None] = None, *, rules: Optional[Iterable[Rule]] = None,
                 **kwargs: Any):
        super().__init__(start_urls, **kwargs)
        self.rules = list(self.rules if rules is None else rules)
        if not self.rules:
            raise ConfigError("RuleSpider needs at least one Rule")
        self._extractors: list[LinkExtractor] = []
        for rule in self.rules:
            if isinstance(rule.callback, str) and not callable(getattr(self, rule.callback, None)):
                raise ConfigError(f"Rule callback {rule.callback!r} is not a method of {type(self).__name__}")
            self._extractors.append(LinkExtractor(allow=_compile(rule.allow), deny=_compile(rule.deny),
                                                  restrict_css=rule.restrict_css))

    def parse_start(self, response: FetchResult, selector: Selector) -> Any:
        """Items (or requests) from a start page; nothing by default."""
        return ()

    def _rule_requests(self, response: FetchResult, selector: Selector) -> Iterator[Request]:
        seen: set[str] = set()
        for index, (rule, extractor) in enumerate(zip(self.rules, self._extractors, strict=True)):
            for url in extractor.extract(selector, response.url):
                if url not in seen:
                    seen.add(url)
                    yield Request(url, callback=self.parse_rule, meta={"rule": index}, priority=rule.priority)

    async def parse(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        async for out in _outputs(self.parse_start(response, selector)):
            yield out
        for request in self._rule_requests(response, selector):
            yield request

    async def parse_rule(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        rule = list(self.rules)[response.meta["rule"]]
        callback = getattr(self, rule.callback) if isinstance(rule.callback, str) else rule.callback
        if callback is not None:
            async for out in _outputs(callback(response, selector)):
                yield out
        if rule.follow or (rule.follow is None and callback is None):
            for request in self._rule_requests(response, selector):
                yield request


# ------------------------------------------------------------------ XML (sitemaps and feeds)
def _declares_dtd(data: Union[str, bytes]) -> bool:
    """Whether an XML document has an internal DTD subset, the only place entities (and entity bombs) are declared. Sitemaps
    and feeds need none, so such a document is not parsed at all."""
    text = data.replace(b"\0", b"").decode("latin-1") if isinstance(data, bytes) else data   # ASCII survives any encoding
    i = text.find("<")                                  # past a byte order mark
    while i >= 0:
        for start, end in (("<?", "?>"), ("<!--", "-->")):
            if text.startswith(start, i):
                stop = text.find(end, i + len(start))
                i = -1 if stop < 0 else text.find("<", stop + len(end))
                break
        else:
            break
    if i < 0 or text[i:i + 9].upper() != "<!DOCTYPE":
        return False
    quote = ""
    for char in text[i + 9:]:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "[>":
            return char == "["
    return False


class _XMLSpider(_TemplateSpider):
    def __init__(self, start_urls: Union[str, Iterable[str], None] = None, **kwargs: Any):
        super().__init__(start_urls, **kwargs)
        base = dict(self.sessions.get(self.default_session or "", {}))       # keeps the default session's headers, proxy, ...
        self.sessions = {**self.sessions, _XML_SESSION: {**base, "tier": 1, "keep_body": True}}

    def _xml_request(self, url: str, callback: Callable[..., Any], *, priority: int = 1, **meta: Any) -> Request:
        return Request(url, callback=callback, session=_XML_SESSION, meta=meta, priority=priority, depth=0)


# ------------------------------------------------------------------ sitemap
def _when(value: Any) -> Optional[datetime]:
    """A date, datetime or W3C date string (``2026``, ``2026-03``, ``2026-03-05T10:00:00Z``) as an aware datetime."""
    if isinstance(value, str):
        text = value.strip()
        try:
            value = datetime.fromisoformat(text + {4: "-01-01", 7: "-01"}.get(len(text), ""))
        except ValueError:
            return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    return None


class SitemapSpider(_XMLSpider):
    """Parse the pages that sitemaps list. A start URL may be a sitemap, a sitemap index, a ``robots.txt`` (its ``Sitemap:``
    lines) or a bare site address (``/sitemap.xml``).

    The child sitemaps of an index do not count towards ``max_pages``; one that cannot be loaded is passed over.

    ``allow`` / ``deny``: regexes for page URLs. ``sitemap_allow``: regexes for which child sitemaps of an index to read.
    ``since`` (a date, datetime or ``"YYYY-MM-DD"``): skip pages whose ``lastmod`` is older; pages without one are kept.
    Override ``parse_page``; ``response.meta["lastmod"]`` holds the sitemap's date."""

    kind = "sitemap"
    allow: Patterns = None
    deny: Patterns = None
    sitemap_allow: Patterns = None
    since: Union[str, date, datetime, None] = None

    def __init__(self, start_urls: Union[str, Iterable[str], None] = None, *, allow: Patterns = None, deny: Patterns = None,
                 sitemap_allow: Patterns = None, since: Union[str, date, datetime, None] = None, **kwargs: Any):
        super().__init__(start_urls, **kwargs)
        self._allow = _compile(self.allow if allow is None else allow)
        self._deny = _compile(self.deny if deny is None else deny)
        self._sitemap_allow = _compile(self.sitemap_allow if sitemap_allow is None else sitemap_allow)
        since = self.since if since is None else since
        self._since = _when(since)
        if since is not None and self._since is None:
            raise ConfigError(f"since must be a date, a datetime or 'YYYY-MM-DD', got {since!r}")
        self._asked: set[str] = set()                           # child sitemaps requested so far

    async def start_requests(self) -> AsyncIterator[Request]:
        self._asked = set()
        for url in self.start_urls:
            if urlsplit(url).path in ("", "/"):
                url = urljoin(url, "/sitemap.xml")
            self._asked.add(url)
            yield self._xml_request(url, self.parse_sitemap_file, level=0)

    def is_recent(self, lastmod: Optional[str]) -> bool:
        changed = _when(lastmod) if lastmod else None
        if self._since is None or changed is None:
            return True
        if lastmod and len(lastmod.strip()) <= 10:              # a day without a time: compare days
            return changed.date() >= self._since.date()
        return changed >= self._since

    async def parse_sitemap_file(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        robots = urlsplit(response.url).path.endswith("/robots.txt")
        try:
            if robots:
                lines = (line.partition(":") for line in response.html.splitlines())
                pages: list[SitemapEntry] = []
                children = [value.strip() for key, _, value in lines if key.strip().lower() == "sitemap"]
            else:
                text = _sitemap_text(response, MAX_SITEMAP_BYTES)
                if _declares_dtd(text):
                    raise ValueError("it declares a DTD (entities are not read)")
                pages, children = parse_sitemap(text)
        except ValueError as exc:
            logger.warning(f"sitemap {response.url} skipped: {exc}")
            return
        for entry in pages:                                     # before the next sitemaps: the page budget is for these
            url = urljoin(response.url, entry.url)
            if _wanted(url, self._allow, self._deny) and self.is_recent(entry.lastmod):
                yield Request(url, callback=self.parse_page, meta={"lastmod": entry.lastmod}, depth=1)
        level = response.meta.get("level", 0)
        for child in children if level < MAX_SITEMAP_DEPTH else []:
            url = urljoin(response.url, child)
            # robots.txt lists sitemaps, not the parts of an index
            if (robots or _wanted(url, self._sitemap_allow, [])) and url not in self._asked and len(self._asked) <= MAX_SITEMAP_FILES:
                self._asked.add(url)
                yield self._xml_request(url, self.parse_sitemap_file, priority=-1, level=level + 1, _no_budget=True)

    async def parse_page(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        yield {"url": response.url, "title": (selector.css("title::text").get() or "").strip(),
               "lastmod": response.meta.get("lastmod")}


# ------------------------------------------------------------------ feeds
_PLAIN_NS = {"", "http://www.w3.org/2005/Atom", "http://purl.org/atom/ns#", "http://purl.org/rss/1.0/",
             "http://my.netscape.com/rdf/simple/0.9/", "http://backend.userland.com/rss2"}
_CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
_DC_NS = "http://purl.org/dc/elements/1.1/"


# a CDATA section (kept as it is), or an "&" that starts no entity or character reference
_BARE_AMPERSAND = re.compile(rb"(<!\[CDATA\[.*?(?:\]\]>|\Z))|&(?!(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z_][\w.-]*);)", re.DOTALL)


def _tag(el: Any) -> tuple[str, str]:
    """(namespace, local name) of an element; comments and the like have neither."""
    if not isinstance(el.tag, str):
        return "", ""
    namespace, _, name = el.tag[1:].partition("}") if el.tag.startswith("{") else ("", "", el.tag)
    return namespace, name


def _text(el: Any) -> str:
    return " ".join("".join(el.itertext()).split())


def _markup(el: Any) -> str:
    """The body of an element: its text, or for inline XHTML (Atom) the markup inside it."""
    if len(el) == 0:
        return (el.text or "").strip()
    inner = "".join(lxml.etree.tostring(child, encoding="unicode") for child in el)
    return ((el.text or "") + inner).strip()


def _web_link(base: str, href: Optional[str]) -> Optional[str]:
    if not href or not href.strip():
        return None
    try:
        url = urljoin(base, href.strip())
        return url if urlsplit(url).scheme in ("http", "https") else None
    except ValueError:
        return None


def _entry(node: Any, feed_url: str) -> dict[str, Any]:
    plain: dict[str, Any] = {}
    extra: dict[tuple[str, str], Any] = {}
    links: list[Any] = []
    tags: list[str] = []
    for child in node:
        namespace, name = _tag(child)
        if name == "link" and namespace in _PLAIN_NS:
            links.append(child)
        elif name == "category" and namespace in _PLAIN_NS:
            tags.append(child.get("term") or _text(child))
        elif namespace in _PLAIN_NS:
            plain.setdefault(name, child)
        else:
            extra.setdefault((namespace, name), child)

    def first(*names: str, read: Callable[[Any], str] = _text, also: tuple[tuple[str, str], ...] = ()) -> Optional[str]:
        for el in [plain.get(n) for n in names] + [extra.get(key) for key in also]:
            if el is not None and (value := read(el)):
                return value
        return None

    link = None
    for el in links:                        # RSS: the text; Atom: href of the "alternate" link
        if el.get("href") is None:
            link = _web_link(el.base or feed_url, el.text)
        elif el.get("rel", "alternate") == "alternate":
            link = _web_link(el.base or feed_url, el.get("href"))
        if link:
            break
    guid = plain.get("guid")
    if link is None and guid is not None and guid.get("isPermaLink") != "false" and _text(guid).startswith(("http:", "https:")):
        link = _web_link(feed_url, _text(guid))
    author = plain.get("author")
    name_el = next((c for c in author if _tag(c)[1] == "name"), None) if author is not None else None
    return {
        "feed": feed_url,
        "title": first("title"),
        "link": link,
        "id": first("guid", "id") or node.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about"),
        "published": first("pubDate", "published", "issued", also=((_DC_NS, "date"),)),
        "updated": first("updated", "modified"),
        "author": _text(name_el) if name_el is not None else first("author", also=((_DC_NS, "creator"),)),
        "summary": first("description", "summary", read=_markup),
        "content": first("content", read=_markup, also=((_CONTENT_NS, "encoded"),)),
        "tags": [t for t in tags if t],
    }


def parse_feed(data: Union[str, bytes], url: str = "") -> list[dict[str, Any]]:
    """The entries of an RSS 0.9x / 1.0 / 2.0 or Atom feed as dicts (``title``, ``link``, ``id``, ``published``, ``updated``,
    ``author``, ``summary``, ``content``, ``tags``, ``feed``). Dates are as written. A document that declares a DTD subset
    (entities) is refused with ``ValueError``; no external entity or DTD is ever loaded."""
    if _declares_dtd(data):
        raise ValueError("it declares a DTD (entities are not read)")
    encoding = None
    if isinstance(data, str):                            # already decoded: whatever the XML declares no longer applies
        data, encoding = data.lstrip("\ufeff \t\r\n").encode("utf-8", "replace"), "utf-8"
    data = data.lstrip()
    if b"\0" not in data:                  # not UTF-16: many feeds write "A & B", and recovery would drop text at each "&"
        data = _BARE_AMPERSAND.sub(lambda m: m.group(1) or b"&amp;", data)
    parser = lxml.etree.XMLParser(recover=True, resolve_entities=False, no_network=True, load_dtd=False, encoding=encoding)
    try:
        root = lxml.etree.fromstring(data, parser=parser, base_url=url or None)
    except (lxml.etree.XMLSyntaxError, ValueError):
        return []
    if root is None:
        return []
    return [_entry(el, url) for el in root.iter() if _tag(el)[1] in ("item", "entry") and _tag(el)[0] in _PLAIN_NS]


class FeedSpider(_XMLSpider):
    """The entries of RSS / Atom feeds. Every entry goes to ``parse_entry``; with ``follow_entries`` its page is opened and
    goes to ``parse_page`` instead, with the entry in ``response.meta["entry"]``.

    ``allow`` / ``deny``: regexes for entry links. A feed's links may point to any site, and they are followed (robots.txt
    applies); give ``allowed_domains`` to limit that."""

    kind = "feed"
    follow_entries = False
    allow: Patterns = None
    deny: Patterns = None

    def __init__(self, start_urls: Union[str, Iterable[str], None] = None, *, follow_entries: Optional[bool] = None,
                 allow: Patterns = None, deny: Patterns = None, **kwargs: Any):
        super().__init__(start_urls, **kwargs)
        if follow_entries is not None:
            self.follow_entries = follow_entries
        self._allow = _compile(self.allow if allow is None else allow)
        self._deny = _compile(self.deny if deny is None else deny)

    def _default_domains(self, hosts: list[str]) -> list[str]:
        return []

    async def start_requests(self) -> AsyncIterator[Request]:
        for url in self.start_urls:
            yield self._xml_request(url, self.parse_feed_file)

    async def parse_feed_file(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        content_type = next((v for k, v in response.headers.items() if k.lower() == "content-type"), "")
        body = response._body
        try:
            data: Union[str, bytes] = response.html
            if body is not None and body.startswith(GZIP_MAGIC):
                data = _sitemap_text(response, MAX_SITEMAP_BYTES)
            elif body is not None and "charset=" not in content_type.lower():
                data = body                                  # let the XML declaration say the encoding
            entries = parse_feed(data, response.url)
        except ValueError as exc:
            logger.warning(f"feed {response.url} skipped: {exc}")
            return
        if not entries:
            logger.warning(f"{response.url} has no feed entries")
        for entry in entries:
            link = entry["link"]
            if (self._allow or self._deny) and not (link and _wanted(link, self._allow, self._deny)):
                continue
            if self.follow_entries and link:
                yield Request(link, callback=self.parse_page, meta={"entry": entry}, depth=1)
            else:
                async for out in _outputs(self.parse_entry(entry)):
                    yield out

    def parse_entry(self, entry: dict[str, Any]) -> Any:
        return [entry]

    async def parse_page(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        from omniscrape.content.page import page_markdown

        yield {**response.meta["entry"], "url": response.url, "markdown": page_markdown(selector.root, response.url)}


# ------------------------------------------------------------------ site to Markdown
def markdown_filename(url: str) -> str:
    """A file name for a page: readable, valid on Windows and Linux, without any folder part, and different for every page
    (a hash of the URL ends it, so names that differ only in case, and device names such as ``CON``, are no problem)."""
    parts = urlsplit(url)
    text = f"{unquote(parts.path)} {parts.query}"
    slug = re.sub(r"[^\w-]+", "-", text).strip("-_")            # no dots, slashes, colons, ...
    slug = slug.encode("utf-8", "ignore")[:80].decode("utf-8", "ignore") or "index"
    return f"{slug}-{hashlib.sha1(url.encode('utf-8', 'surrogatepass')).hexdigest()[:10]}.md"


def save_markdown(folder: Union[str, "os.PathLike[str]"], url: str, title: str, markdown: str) -> str:
    """Write one page as ``folder/<markdown_filename>`` with its URL and title in a front-matter block, and return the path.
    The same page gets the same file every time; a file is never left half written."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / markdown_filename(canonicalize(url))
    head = f"---\nurl: {json.dumps(url, ensure_ascii=False)}\ntitle: {json.dumps(title, ensure_ascii=False)}\n---\n\n"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(head + markdown.rstrip() + "\n", encoding="utf-8", errors="replace", newline="\n")
    os.replace(temporary, path)
    return str(path)


class MarkdownSpider(_TemplateSpider):
    """Every page of a site (within scope and ``allow`` / ``deny``) as clean Markdown, without navigation and footers.

    With ``output_dir`` each page is written to a ``.md`` file there (URL and title in a front-matter block) and the yielded
    record holds ``url``, ``title`` and ``file``; without it the record holds ``markdown``. ``main_content=True`` keeps only
    the main content (articles) instead of the whole page."""

    kind = "markdown"
    allow: Patterns = None
    deny: Patterns = None
    main_content = False
    output_dir: Union[str, "os.PathLike[str]", None] = None

    def __init__(self, start_urls: Union[str, Iterable[str], None] = None, *,
                 output_dir: Union[str, "os.PathLike[str]", None] = None, allow: Patterns = None, deny: Patterns = None,
                 main_content: Optional[bool] = None, **kwargs: Any):
        super().__init__(start_urls, **kwargs)
        if output_dir is not None:
            self.output_dir = output_dir
        if main_content is not None:
            self.main_content = main_content
        self.links = LinkExtractor(allow=_compile(self.allow if allow is None else allow),
                                   deny=_compile(self.deny if deny is None else deny))

    def to_markdown(self, response: FetchResult, selector: Selector) -> str:
        if self.main_content:
            from omniscrape.content.markdown import fit_markdown

            return fit_markdown(response.html, url=response.url, links=True)
        from omniscrape.content.page import page_markdown

        return page_markdown(selector.root, response.url)

    async def parse(self, response: FetchResult, selector: Selector) -> AsyncIterator[Any]:
        content_type = next((v for k, v in response.headers.items() if k.lower() == "content-type"), "").lower()
        if content_type and "html" not in content_type and not content_type.startswith("text/"):
            return
        record: dict[str, Any] = {"url": response.url, "title": " ".join((selector.css("title::text").get() or "").split())}
        markdown = self.to_markdown(response, selector)
        if self.output_dir is None:
            record["markdown"] = markdown
        else:
            record["file"] = await asyncio.to_thread(self.save, record["url"], record["title"], markdown)
        yield record
        for url in self.links.extract(selector, response.url):
            yield Request(url)

    def save(self, url: str, title: str, markdown: str) -> str:
        """Write one page into ``output_dir``; override for another layout or format."""
        assert self.output_dir is not None
        return save_markdown(self.output_dir, url, title, markdown)
