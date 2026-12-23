"""``stats.repeated_pages`` and ``stats.soft_404_pages``: repeated content and "not found" pages served with status 200 are
reported (and nothing else)."""

import pytest

from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.models import FetchResult
from omniscrape.observability.events import CRAWL_COUNTERS
from omniscrape.parsers.selector import Selector

TEXT = "A long enough product description with many different words in it, so that two pages can be compared. " * 4
BASE = "https://shop.example/"


def page(body=TEXT, title="Shop", heading="", extra=""):
    head = f"<h1>{heading}</h1>" if heading else ""
    return f"<html><head><title>{title}</title></head><body>{head}<p>{body}</p>{extra}</body></html>"


async def crawl(pages, headers=None, **options):
    """``pages``: path -> html; every one of them is a start URL."""
    seen = []

    class Client:
        async def fetch(self, url, **kwargs):
            return FetchResult(url=url, status_code=200, html=pages[url.removeprefix(BASE)], headers=headers or {})

        async def close(self):
            pass

    class All(Spider):
        name = "all"
        start_urls = [BASE + path for path in pages]
        concurrency = 1

        async def parse(self, response, selector):
            seen.append((response.url.removeprefix(BASE), list(response.warnings)))
            yield {"url": response.url}

    stats = await CrawlEngine(All(), client=Client(), obey_robots=False, tier=1, **options).run()
    return stats, dict(seen)


async def test_repeated_content_is_counted_and_flagged_but_still_parsed():
    stats, warnings = await crawl({
        "a": page(),
        "b": page(title="Another title", extra="<script>var token = 'b-1';</script><style>p{}</style>"),
        "c": page(TEXT + " One more word."),
        "d": page(extra='<img src="/d.jpg">'),                     # same text, another picture: not the same page
        "e": "<p>   " + TEXT.replace(" ", "\n  ") + "</p>",        # white space aside
    })
    assert (stats.repeated_pages, stats.pages, stats.items) == (2, 5, 5)
    assert warnings["a"] == warnings["c"] == warnings["d"] == []
    assert warnings["b"] == [f"repeated content: {BASE}b shows the same text and images as {BASE}a"]
    assert warnings["e"][0].endswith(BASE + "a")


async def test_short_pages_and_one_url_fetched_twice_are_not_repeats():
    stats, _ = await crawl({"a": page("Nothing here yet."), "b": page("Nothing here yet.")})
    assert stats.repeated_pages == 0

    class Twice(Spider):
        name = "twice"

        async def start_requests(self):
            yield Request(BASE + "a", dont_filter=True)
            yield Request(BASE + "a", dont_filter=True)

    class Client:
        async def fetch(self, url, **kwargs):
            return FetchResult(url=url, status_code=200, html=page())

        async def close(self):
            pass

    stats = await CrawlEngine(Twice(), client=Client(), obey_robots=False, tier=1).run()
    assert (stats.pages, stats.repeated_pages) == (2, 0)


@pytest.mark.parametrize("title, heading", [
    ("Page Not Found | Acme", ""),
    ("404 Not Found", ""),
    ("404: This page could not be found.", ""),
    ("Acme", "Oops! Page not found."),
    ("Acme", "Sorry, we couldn\u2019t find the page you were looking for"),
    ("Error 404 - Acme Store", "Uh oh"),
    ("404", "Not found"),
    ("Seite nicht gefunden \u2013 Acme", ""),
    ("\u9875\u9762\u4e0d\u5b58\u5728", ""),
    ("The page you are looking for does not exist", ""),
])
async def test_not_found_pages_served_with_200(title, heading):
    stats, warnings = await crawl({"x": page("Try the search box.", title, heading)})
    assert stats.soft_404_pages == 1 and stats.pages == 1 and stats.items == 1
    assert warnings["x"] == [f"not found page: {BASE}x says there is no such page, with HTTP 200"]


@pytest.mark.parametrize("html", [
    page("We sell 404 kinds of bolts.", "404 Bolts | Acme", "404 bolts"),
    page("The Peugeot 404 is a car.", "404 - Classic Cars", "Peugeot 404"),
    page("Results.", "Not found: a detective novel | Books", "Not Found"),
    page("Room 404 is on the fourth floor.", "Room 404", "404"),
    page("How to design a helpful one.", "Designing a better page not found screen", "Designing a page not found screen"),
    page("Contact us if your parcel is lost.", "Parcel not found? What to do", "Parcel not found"),
    page("The server has nothing at that address. " * 80, "404 Not Found - HTTP reference", "404 Not Found"),   # about it
    page("Welcome to our shop.", "Acme", "Acme", '<div style="display:none">page not found</div>'),
])
async def test_ordinary_pages_are_not_flagged(html):
    stats, _ = await crawl({"x": html})
    assert stats.soft_404_pages == 0


async def test_navigation_does_not_make_a_missing_page_long():
    menu = "<nav>" + "<a href='/c'>A category of the shop</a> " * 200 + "</nav>"
    stats, _ = await crawl({"x": page("Try again.", "Page not found", "", menu)})
    assert stats.soft_404_pages == 1


async def test_checks_can_be_off_and_skip_what_is_not_html():
    pages = {"a": page(title="404 Not Found"), "b": page(title="404 Not Found")}
    stats, _ = await crawl(pages, page_checks=False)
    assert (stats.soft_404_pages, stats.repeated_pages) == (0, 0)
    stats, _ = await crawl(pages, headers={"Content-Type": "application/json"})
    assert (stats.soft_404_pages, stats.repeated_pages) == (0, 0)
    stats, _ = await crawl(pages, headers={"content-type": "text/html; charset=utf-8"})
    assert (stats.soft_404_pages, stats.repeated_pages) == (2, 1)
    assert stats.to_dict()["soft_404_pages"] == 2 and stats.to_dict()["repeated_pages"] == 1
    assert {"matches", "repeated_pages", "soft_404_pages"} <= CRAWL_COUNTERS


def test_a_title_full_of_spaces_does_not_hold_the_crawl_up():
    """Splitting the raw title took quadratic time: 1.5 s for 8,000 spaces, minutes for a hostile page."""
    import time

    from omniscrape.crawler.engine import _looks_not_found

    start = time.perf_counter()
    assert not _looks_not_found(Selector(page(title="Shop" + " " * 50_000 + "sale")).root)
    assert _looks_not_found(Selector(page(body="Gone.", title="Page not found" + " " * 50_000 + "| Shop")).root)
    assert time.perf_counter() - start < 5


def test_the_text_of_a_large_page_is_read_once_per_node():
    """Scripts and styles are left out without an XPath predicate (quadratic on large pages)."""
    from omniscrape.crawler.engine import _visible_text

    html = "<body>" + "<div><p>word</p><script>x(1)</script>tail<style>a{}</style></div>" * 3 + "</body>"
    assert _visible_text(Selector(html).root) == "wordtail" * 3


@pytest.mark.parametrize("one, other", [
    ('<img data-src="/1.jpg">', '<img data-src="/2.jpg">'), ('<img srcset="/1.jpg 2x">', '<img srcset="/2.jpg 2x">'),
    ('<picture><source srcset="/1.webp"></picture>', '<picture><source srcset="/2.webp"></picture>'),
    ('<iframe src="/map/1"></iframe>', '<iframe src="/map/2"></iframe>'),
])
async def test_lazy_images_and_frames_tell_pages_apart(one, other):
    stats, _ = await crawl({"a": page(extra=one), "b": page(extra=other), "c": page(extra=one)})
    assert stats.repeated_pages == 1
