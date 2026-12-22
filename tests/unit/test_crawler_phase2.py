"""Crawler correctness (C1 to C7). No network: a real ``OmniClient`` with scripted fetchers in place of HTTP and browser."""

import asyncio
import gzip
import inspect
import logging
import random
import selectors
import sqlite3

import pytest

from omniscrape.client import OmniClient
from omniscrape.crawler import CrawlEngine, Request, RequestQueue, Spider
from omniscrape.crawler import sitemap as sitemap_module
from omniscrape.crawler.sitemap import gunzip_bounded, parse_sitemap, sitemap_entries, sitemap_urls
from omniscrape.crawler.throttle import DomainThrottle
from omniscrape.crawler.urls import canonicalize, fingerprint
from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.models import FetchResult
from omniscrape.storage.base import BaseStorage

A, B, C = "http://a.test", "http://b.test", "http://c.test"
SHELL = ('<html><head><script src="/a.js"></script></head><body><div id="root"></div>' + "<!-- pad -->" * 60
         + "</body></html>")


def page(url, text="hello", *, status=200, final=None, headers=None, tier=1):
    html = text if text.startswith("<") else f"<html><body><p>{text} {'word ' * 60}</p></body></html>"
    return FetchResult(url=final or url, status_code=status, html=html, fetcher_tier=tier,
                       headers={"content-type": "text/html", **(headers or {})})


def raw(url, text, status=200):
    """A response with exactly this body (robots.txt, sitemaps)."""
    return FetchResult(url=url, status_code=status, html=text)


class Fetcher(BaseFetcher):
    """``respond(url, kwargs)`` returns a FetchResult (or an awaitable of one), or raises."""

    def __init__(self, respond=None, tier=1):
        self.tier = tier
        self.respond = respond or (lambda url, kw: page(url, url, tier=tier))
        self.calls: list[dict] = []

    async def fetch(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        out = self.respond(url, kwargs)
        return await out if inspect.isawaitable(out) else out

    async def close(self):
        return None

    @property
    def urls(self):
        return [c["url"] for c in self.calls]


def make_client(respond=None, browser=None, **kw):
    kw.setdefault("retries", 0)
    client = OmniClient(**kw)
    http = client._fetchers["http"] = Fetcher(respond)
    client._fetchers["browser"] = Fetcher(browser, tier=2)
    return client, http, client._fetchers["browser"]


def spider(urls, parse=None, **attrs):
    """A spider that records what it parsed; ``parse(response)`` returns extra output."""
    class Recorder(Spider):
        name = "phase2"
        start_urls = list(urls)

        def __init__(self):
            self.parsed: list[str] = []
            self.results: list[FetchResult] = []

        async def parse(self, response, selector):
            self.parsed.append(response.url)
            self.results.append(response)
            for out in (parse(response) if parse else []):
                yield out

    for key, value in attrs.items():
        setattr(Recorder, key, value)
    return Recorder()


async def run(engine, timeout=20):
    return await asyncio.wait_for(engine.run(), timeout)


def two_sites(n, first=A, second=B):
    return [f"{first}/{i}" for i in range(n)] + [f"{second}/{i}" for i in range(n)]


# ------------------------------------------------------------------ C1: one site never makes another wait
async def test_a_delayed_site_does_not_block_another():
    client, http, _ = make_client()
    s = spider(two_sites(8))                        # more pages of A than there are workers
    await run(CrawlEngine(s, client=client, obey_robots=False, concurrency=4, per_domain_concurrency=1, download_delay=0.05))
    assert http.urls.index(f"{B}/0") < http.urls.index(f"{A}/1") and len(s.parsed) == 16


async def test_two_delayed_sites_take_the_ideal_number_of_delay_slots():
    now = [0.0]

    async def sleep(seconds):
        end = now[0] + seconds
        for _ in range(5):
            await asyncio.sleep(0)
        now[0] = max(now[0], end)

    client, http, _ = make_client()
    starts: dict[str, list[float]] = {}
    http.respond = lambda url, kw: starts.setdefault(url.split("/")[2], []).append(now[0]) or page(url)
    engine = CrawlEngine(spider(two_sites(6)), client=client, obey_robots=False, concurrency=4)
    engine.throttle = DomainThrottle(1, 10.0, clock=lambda: now[0], sleep=sleep)
    await run(engine)
    assert starts["a.test"] == starts["b.test"] == [0.0, 10.0, 20.0, 30.0, 40.0, 50.0]


async def test_a_slow_site_leaves_a_worker_for_the_others():
    release = asyncio.Event()

    async def respond(url, kw):
        if url.startswith(A):
            await release.wait()
        return page(url, url)

    client, http, _ = make_client(respond)
    s = spider(two_sites(8))
    task = asyncio.create_task(CrawlEngine(s, client=client, obey_robots=False, concurrency=4).run())
    for _ in range(400):
        if len(s.parsed) >= 8:
            break
        await asyncio.sleep(0.005)
    assert sorted(s.parsed) == sorted(f"{B}/{i}" for i in range(8))       # all of B while every A request hangs
    release.set()
    await asyncio.wait_for(task, 10)
    assert len(s.parsed) == 16


class VirtualSelector(selectors.SelectSelector):
    """Never sleeps: waiting just moves the loop's clock on, so seconds of crawl delay take no time."""

    now = 0.0

    def select(self, timeout=None):
        assert timeout is not None, "nothing is scheduled: the crawl hangs"
        self.now += max(timeout, 1e-7)
        return super().select(0)


def run_virtual(scenario):
    selector = VirtualSelector()
    loop = asyncio.SelectorEventLoop(selector)
    loop.time = lambda: selector.now
    try:
        return loop.run_until_complete(scenario(loop))
    finally:
        loop.close()


def slow_and_delayed(delay, slow_pages, delayed_pages):
    """A: 10 s per page. B: quick, but ``delay`` seconds between requests. Returns the start times of each site."""
    async def scenario(loop):
        starts: dict[str, list[float]] = {"a.test": [], "b.test": []}

        async def respond(url, kw):
            starts[url.split("/")[2]].append(loop.time())
            await asyncio.sleep(10 if url.startswith(A) else 0.1)
            return page(url)

        client, _, _ = make_client(respond)
        urls = [f"{A}/{i}" for i in range(slow_pages)] + [f"{B}/{i}" for i in range(delayed_pages)]
        engine = CrawlEngine(spider(urls), client=client, obey_robots=False, concurrency=5)
        engine.throttle = DomainThrottle(5, clock=loop.time)
        engine.throttle.set_floor("b.test", delay)
        await engine.run()
        return starts["a.test"], starts["b.test"]

    return run_virtual(scenario)


def test_the_last_worker_waits_for_a_delayed_site_instead_of_joining_a_slow_one():
    _, delayed = slow_and_delayed(1.0, slow_pages=60, delayed_pages=20)
    assert len(delayed) == 20 and delayed[-1] < 21        # 19 delays of 1 s; taking every worker for A gave 127 s


def test_the_last_worker_does_not_wait_for_a_turn_that_is_far_off():
    slow, _ = slow_and_delayed(30.0, slow_pages=20, delayed_pages=2)
    assert slow[4] < 1                                    # all five workers on A until B's turn comes near


async def test_a_paused_site_does_not_block_another():
    def respond(url, kw):
        if url == f"{A}/0":
            return page(url, status=429, headers={"retry-after": "0.4"})
        return page(url, url)

    client, http, _ = make_client(respond)
    await run(CrawlEngine(spider(two_sites(4)), client=client, obey_robots=False, concurrency=2,
                          per_domain_concurrency=1))
    assert max(http.urls.index(f"{B}/{i}") for i in range(4)) < http.urls.index(f"{A}/1")


async def test_robots_crawl_delay_holds_back_only_its_own_site():
    def respond(url, kw):
        if url.endswith("/robots.txt"):
            return raw(url, "User-agent: *\nCrawl-delay: 0.3\n") if url.startswith(A) else raw(url, "", 404)
        return page(url, url)

    client, http, _ = make_client(respond)
    await run(CrawlEngine(spider(two_sites(5)), client=client, concurrency=3))
    pages = [u for u in http.urls if not u.endswith("robots.txt")]
    assert max(pages.index(f"{B}/{i}") for i in range(5)) < pages.index(f"{A}/1")


async def test_a_slow_robots_txt_does_not_block_another_site():
    release = asyncio.Event()

    async def respond(url, kw):
        if url == f"{A}/robots.txt":
            await release.wait()
        return page(url, status=404) if url.endswith("robots.txt") else page(url, url)

    client, http, _ = make_client(respond)
    s = spider(two_sites(6))
    task = asyncio.create_task(CrawlEngine(s, client=client, concurrency=2).run())
    for _ in range(400):
        if len(s.parsed) >= 6:
            break
        await asyncio.sleep(0.005)
    assert sorted(s.parsed) == sorted(f"{B}/{i}" for i in range(6))
    release.set()
    await asyncio.wait_for(task, 10)
    assert len(s.parsed) == 12


async def test_more_new_sites_than_robots_slots_are_all_crawled_with_little_rescanning():
    async def respond(url, kw):
        if url.endswith("robots.txt"):
            for _ in range(len(url) % 4):
                await asyncio.sleep(0)
            return raw(url, "", 404)
        return page(url, url)

    client, _, _ = make_client(respond)
    urls = [f"http://s{i}.test/" for i in range(200)]
    s = spider(urls)
    engine = CrawlEngine(s, client=client, concurrency=2)
    looked = [0]
    ready_now = engine._ready_now

    def counting(site, req):
        looked[0] += 1
        return ready_now(site, req)

    engine._ready_now = counting
    await run(engine)
    assert sorted(s.parsed) == sorted(urls)
    assert looked[0] < 2000                      # a few looks per site, not one per waiting site per robots.txt


async def test_requests_per_minute_does_not_make_a_worker_wait_while_another_site_is_ready():
    client, http, _ = make_client(requests_per_minute=1)
    client._rate_limiter.WINDOW_S = 0.3
    await run(CrawlEngine(spider(two_sites(2)), client=client, obey_robots=False, concurrency=1))
    assert http.urls == [f"{A}/0", f"{B}/0", f"{A}/1", f"{B}/1"]


async def test_order_is_priority_then_first_in_first_out_across_sites():
    def extra(response):
        if response.url == f"{A}/start":
            return [Request(f"{A}/low1"), Request(f"{B}/low2"), Request(f"{C}/high", priority=5), Request(f"{A}/low3")]
        return []

    client, http, _ = make_client()
    await run(CrawlEngine(spider([f"{A}/start"], extra), client=client, obey_robots=False, concurrency=1))
    assert http.urls == [f"{A}/start", f"{C}/high", f"{A}/low1", f"{B}/low2", f"{A}/low3"]


# ------------------------------------------------------------------ C2: redirects
def redirecting(targets):
    return lambda url, kw: page(url, targets.get(url, url), final=targets.get(url))


async def test_an_offsite_redirect_is_counted_and_not_parsed():
    client, _, _ = make_client(redirecting({f"{A}/out": f"{B}/landing"}))
    s = spider([f"{A}/out", f"{A}/in"])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, allowed_domains=["a.test"]))
    assert s.parsed == [f"{A}/in"] and stats.filtered_offsite == 1 and stats.pages == 1


async def test_an_allowed_www_domain_covers_the_bare_domain_but_no_other_subdomain():
    client, _, _ = make_client(redirecting({"http://www.e.test/": "http://e.test/"}))
    links = [Request("http://e.test/a"), Request("http://www.e.test/b"), Request("http://blog.e.test/c")]
    s = spider(["http://www.e.test/"], lambda r: links if r.url == "http://e.test/" else [])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, allowed_domains=["www.e.test"], concurrency=1))
    assert s.parsed == ["http://e.test/", "http://e.test/a", "http://www.e.test/b"] and stats.filtered_offsite == 1


async def test_pages_are_deduplicated_on_the_final_url():
    targets = {f"{A}/r1": f"{A}/target", f"{A}/r2": f"{A}/target"}
    client, http, _ = make_client(redirecting(targets))
    s = spider([f"{A}/r1", f"{A}/r2", f"{A}/target"], lambda r: [Request(f"{A}/target")])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, concurrency=1))
    assert s.parsed == [f"{A}/target"] and stats.pages == 1
    assert f"{A}/target" not in http.urls          # the request still waiting for it was dropped, not fetched again


async def test_a_waiting_request_with_another_callback_is_not_dropped_by_a_redirect():
    seen = []

    class Two(Spider):
        name = "two"

        async def start_requests(self):
            yield Request(f"{A}/r")
            yield Request(f"{A}/target", callback=self.detail)

        async def parse(self, response, selector):
            seen.append(("parse", response.url))
            yield {}

        async def detail(self, response, selector):
            seen.append(("detail", response.url))
            yield {}

    client, _, _ = make_client(redirecting({f"{A}/r": f"{A}/target"}))
    await run(CrawlEngine(Two(), client=client, obey_robots=False, concurrency=1))
    assert seen == [("parse", f"{A}/target"), ("detail", f"{A}/target")]


async def test_a_redirect_to_a_disallowed_path_is_not_parsed():
    def respond(url, kw):
        if url.endswith("/robots.txt"):
            return raw(url, "User-agent: *\nDisallow: /private\n")
        return redirecting({f"{A}/r": f"{A}/private/x"})(url, kw)

    client, _, _ = make_client(respond)
    s = spider([f"{A}/r"])
    stats = await run(CrawlEngine(s, client=client))
    assert s.parsed == [] and stats.robots_blocked == 1


async def test_the_final_url_is_still_known_after_a_resume(tmp_path):
    path = str(tmp_path / "q.db")
    client, http, _ = make_client(redirecting({f"{A}/r": f"{A}/target", f"{A}/r2": f"{A}/target"}))
    s = spider([f"{A}/r", f"{A}/r2"])
    await run(CrawlEngine(s, client=client, obey_robots=False, concurrency=1, max_pages=1, queue_path=path))
    later = spider([f"{A}/r", f"{A}/r2"], lambda r: [Request(f"{A}/target")])
    stats = await run(CrawlEngine(later, client=client, obey_robots=False, concurrency=1, queue_path=path))
    assert s.parsed == [f"{A}/target"] and later.parsed == [] and stats.duplicates == 1


# ------------------------------------------------------------------ C3: sitemaps
def urlset(*urls, lastmod=None):
    stamp = f"<lastmod>{lastmod}</lastmod>" if lastmod else ""
    return "<urlset>" + "".join(f"<url><loc>{u}</loc>{stamp}</url>" for u in urls) + "</urlset>"


def with_body(url, body, html=None):
    """A response as ``fetch(keep_body=True)`` returns it: the decoded text, and the raw bytes in ``_body``."""
    result = FetchResult(url=url, status_code=200, html=body.decode("utf-8", "replace") if html is None else html)
    result._body = body
    return result


async def test_gzip_is_recognised_by_its_magic_bytes():
    body = gzip.compress(urlset(f"{A}/x").encode())
    client, http, _ = make_client(lambda url, kw: with_body(url, body))
    assert await sitemap_urls(client, f"{A}/sitemap") == [f"{A}/x"]
    assert http.calls[0]["keep_body"] is True


async def test_a_sitemap_that_is_not_gzip_keeps_the_charset_the_fetcher_used():
    listed = urlset(f"{A}/caf\u00e9")
    client, _, _ = make_client(lambda url, kw: with_body(url, listed.encode("latin-1"), html=listed))
    assert await sitemap_urls(client, f"{A}/sitemap.xml") == [f"{A}/caf\u00e9"]


def test_text_sitemaps_and_lastmod():
    pages, children = parse_sitemap(f"\ufeff{A}/one\n{A}/two\n\n")
    assert [p.url for p in pages] == [f"{A}/one", f"{A}/two"] and children == []
    assert parse_sitemap("Not Found") == ([], [])
    pages, _ = parse_sitemap(urlset(f"{A}/x", lastmod="2026-05-01"))
    assert pages[0].lastmod == "2026-05-01"


def test_decompression_is_bounded_and_entities_are_not_expanded():
    bomb = gzip.compress(b"0" * 2_000_000)
    with pytest.raises(ValueError, match="more than"):
        gunzip_bounded(bomb, 100_000)
    assert gunzip_bounded(gzip.compress(b"ab") + gzip.compress(b"cd"), 10) == b"abcd"
    with pytest.raises(ValueError):
        gunzip_bounded(gzip.compress(b"abc")[:-6], 100)
    laughs = ('<?xml version="1.0"?><!DOCTYPE u [<!ENTITY a "http://boom.test/">]>'
              "<urlset><url><loc>&a;&a;</loc></url></urlset>")
    assert parse_sitemap(laughs)[0] == []


async def test_a_zip_bomb_sitemap_is_skipped():
    body = gzip.compress(urlset(f"{A}/x").encode() + b" " * 100_000)
    client, _, _ = make_client(lambda url, kw: with_body(url, body))
    assert await sitemap_entries(client, f"{A}/s.xml.gz", max_bytes=10_000) == []


async def test_child_sitemaps_are_fetched_in_parallel_within_the_throttle_and_keep_their_order():
    index = "<sitemapindex>" + "".join(f"<sitemap><loc>/s{i}.xml</loc></sitemap>" for i in range(6)) + "</sitemapindex>"
    running, peak, two = [0], [0], asyncio.Event()

    async def respond(url, kw):
        if url.endswith("/index.xml"):
            return raw(url, index)
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        if running[0] == 2:
            two.set()
        await two.wait()                        # one at a time would never get past this
        await asyncio.sleep(0.02)               # stay in flight, so that a third at once would be counted
        running[0] -= 1
        return raw(url, urlset(url[:-4]))

    client, _, _ = make_client(respond)
    found = await asyncio.wait_for(sitemap_urls(client, f"{A}/index.xml", throttle=DomainThrottle(2)), 10)
    assert found == [f"{A}/s{i}" for i in range(6)] and peak[0] == 2


def test_only_the_address_of_a_page_is_taken_from_a_sitemap():
    images = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
              'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"><url><loc>http://a.test/1</loc>'
              "<image:image><image:loc>http://a.test/1.jpg</image:loc></image:image></url></urlset>")
    assert parse_sitemap(images) == parse_sitemap(urlset("http://a.test/1"))
    assert [e.url for e in parse_sitemap("<urlset><loc>http://a.test/bare</loc></urlset>")[0]] == ["http://a.test/bare"]
    assert parse_sitemap("<sitemapindex><loc>http://a.test/s.xml</loc></sitemapindex>") == ([], ["http://a.test/s.xml"])


async def test_offsite_sitemap_urls_do_not_use_up_the_limit():
    listed = urlset(*[f"{B}/{i}" for i in range(20)], *[f"{A}/{i}" for i in range(20)])

    def respond(url, kw):
        return raw(url, listed) if url.endswith("sitemap.xml") else page(url)

    client, _, _ = make_client(respond)
    stats = await run(CrawlEngine(spider([f"{A}/"]), client=client, obey_robots=False, start_from_sitemap=True,
                                  max_pages=5, allowed_domains=["a.test"]))
    assert stats.pages == 5 and stats.filtered_offsite == 20


async def test_the_child_sitemap_cap_does_not_count_the_index_and_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(sitemap_module, "MAX_SITEMAP_FILES", 3)
    index = "<sitemapindex>" + "".join(f"<sitemap><loc>/s{i}.xml</loc></sitemap>" for i in range(5)) + "</sitemapindex>"
    client, http, _ = make_client(lambda u, k: raw(u, index if u.endswith("index.xml") else urlset(u[:-4])))
    with caplog.at_level(logging.WARNING):
        found = await sitemap_urls(client, f"{A}/index.xml")
    assert found == [f"{A}/s{i}" for i in range(3)] and len(http.calls) == 4
    assert sum("more than 3 child sitemaps" in r.getMessage() for r in caplog.records) == 1


async def test_a_client_that_rejects_a_sitemap_fetch_is_reported_as_an_error(caplog):
    def respond(url, kw):
        raise TypeError("unexpected keyword argument")

    client, _, _ = make_client(respond)
    assert await sitemap_urls(client, f"{A}/sitemap.xml") == []
    assert any(r.levelno == logging.ERROR and "sitemap fetch failed" in r.getMessage() for r in caplog.records)


async def test_sitemap_seeding_hands_lastmod_to_the_callback():
    def respond(url, kw):
        if url.endswith("robots.txt"):
            return page(url, status=404)
        if url.endswith("sitemap.xml"):
            return raw(url, urlset(f"{A}/from-map", lastmod="2026-05-01"))
        return page(url, url)

    client, _, _ = make_client(respond)
    s = spider([f"{A}/"])
    await run(CrawlEngine(s, client=client, start_from_sitemap=True, concurrency=2))
    assert {r.url: r.meta for r in s.results}[f"{A}/from-map"] == {"sitemap_lastmod": "2026-05-01"}


# ------------------------------------------------------------------ C4: rendering by default
def shells(url, kw):
    return page(url, SHELL)


async def test_a_default_crawl_renders_a_client_side_page_and_tier_1_does_not():
    client, http, browser = make_client(shells)
    s = spider([f"{A}/app"])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False))
    assert [r.fetcher_tier for r in s.results] == [2] and stats.browser_pages == 1 and len(http.calls) == 1

    client, http, browser = make_client(shells)
    s = spider([f"{A}/app"])
    await run(CrawlEngine(s, client=client, obey_robots=False, tier=1))
    assert [r.fetcher_tier for r in s.results] == [1] and browser.calls == []


@pytest.mark.parametrize("budget", [0, 2])
async def test_max_browser_pages_is_exact_under_concurrency(budget):
    client, http, browser = make_client(shells)
    s = spider([f"{A}/d{i}/page" for i in range(6)])          # six URL patterns, so nothing goes to the browser directly
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, concurrency=6, max_browser_pages=budget))
    assert len(browser.calls) == budget and stats.pages == 6 and stats.browser_pages == budget


async def test_a_pattern_of_shells_goes_to_the_browser_directly_and_is_rechecked():
    client, http, browser = make_client(shells)
    await run(CrawlEngine(spider([f"{A}/product/{i}" for i in range(25)]), client=client, obey_robots=False, concurrency=1))
    assert len(browser.calls) == 25
    assert len(http.calls) == 5                       # 3 to learn, then every 10th of the 22 that skip it


async def test_the_recheck_drops_the_shortcut_when_the_page_was_fine():
    client, http, browser = make_client(lambda u, k: page(u, SHELL) if int(u.rsplit("/", 1)[1]) < 12 else page(u))
    await run(CrawlEngine(spider([f"{A}/p/{i}" for i in range(20)]), client=client, obey_robots=False, concurrency=1))
    assert len(browser.calls) == 12 and len(http.calls) == 11


@pytest.mark.parametrize("shells_first", [True, False])
async def test_two_shells_among_static_pages_take_two_browser_fetches(shells_first):
    static = [f"post-{i}" for i in range(40)]
    order = ["login", "cart", *static] if shells_first else [*static[:20], "login", "cart", *static[20:]]
    client, _, browser = make_client(lambda u, k: page(u, SHELL) if u.endswith(("login", "cart")) else page(u))
    await run(CrawlEngine(spider([f"{A}/{n}" for n in order]), client=client, obey_robots=False, concurrency=1))
    assert [u.rsplit("/", 1)[1] for u in browser.urls] == ["login", "cart"]


# ------------------------------------------------------------------ a failed render
@pytest.mark.parametrize("failure", ["error", "status"])
async def test_a_failed_render_keeps_the_page_http_delivered(failure):
    def render(url, kw):
        if failure == "error":
            raise TimeoutError("render timed out")
        return page(url, "<p></p>", status=500, tier=2)

    client, http, browser = make_client(shells, render)
    s = spider([f"{A}/product/{i}" for i in range(6)])          # the last three skip HTTP first, and fall back to it
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, concurrency=1))
    assert (stats.pages, stats.failed, stats.browser_pages) == (6, 0, 0)
    assert len(http.calls) == 6 and len(browser.calls) == 6
    assert all(r.status_code == 200 and r.fetcher_tier == 1 and "not rendered" in r.warnings[0] for r in s.results)


async def test_a_rate_limited_render_still_pauses_the_site():
    client, _, _ = make_client(shells, lambda u, k: page(u, "<p></p>", status=429, headers={"retry-after": "0.2"}, tier=2))
    engine = CrawlEngine(spider([f"{A}/x"]), client=client, obey_robots=False)
    pauses = []
    engine.throttle.pause = lambda site, seconds: pauses.append((site, seconds))
    stats = await run(engine)
    assert stats.pages == 1 and pauses == [("a.test", 0.2)]


async def test_a_blocked_render_is_reported_as_blocked():
    client, _, _ = make_client(shells, lambda u, k: page(u, "<p>x</p>", status=403, tier=2,
                                                         headers={"cf-mitigated": "challenge"}))
    s = spider([f"{A}/x"])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, block_pause_s=0))
    assert (stats.blocked, stats.failed, stats.pages) == (1, 1, 0) and s.parsed == []


async def test_a_missing_browser_does_not_fail_the_crawl():
    def missing(url, kw):
        raise RuntimeError("BrowserType.launch: Executable doesn't exist; run playwright install")

    client, http, browser = make_client(shells, missing)
    s = spider([f"{A}/product/{i}" for i in range(5)])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, concurrency=1))
    assert stats.pages == 5 and stats.failed == 0 and len(browser.calls) == 1
    assert "not rendered" in s.results[0].warnings[0]


async def test_a_blocked_page_is_never_rendered():
    client, _, browser = make_client(lambda url, kw: page(url, SHELL, headers={"cf-mitigated": "challenge"}))
    stats = await run(CrawlEngine(spider([f"{A}/x"]), client=client, obey_robots=False, block_pause_s=0))
    assert stats.blocked == 1 and browser.calls == []


# ------------------------------------------------------------------ C5: request bodies
def test_request_bodies_change_the_method_and_the_fingerprint():
    assert Request(A).method == "GET" and Request(A, data={"q": "1"}).method == "POST"
    assert Request(A, method="PUT", json=[1]).method == "PUT"
    one, two = Request(A, data={"q": "1"}), Request(A, data={"q": "2"})
    assert len({one.fingerprint(), two.fingerprint(), Request(A, method="POST").fingerprint()}) == 3
    assert Request(A, json={"a": 1, "b": 2}).fingerprint() == Request(A, json={"b": 2, "a": 1}).fingerprint()
    assert Request(A).fingerprint() == fingerprint(A)          # unchanged, so old queue files still match
    with pytest.raises(ConfigError):
        Request(A, data={}, json={})


@pytest.mark.parametrize("persist", [False, True])
async def test_bodies_are_sent_persisted_and_kept_apart(tmp_path, persist):
    path = str(tmp_path / "q.db") if persist else None
    requests = [Request(f"{A}/api", data={"page": "1"}), Request(f"{A}/api", data={"page": "2"}),
                Request(f"{A}/api", data={"page": "1"}), Request(f"{A}/api", json={"page": 1}),
                Request(f"{A}/api", data=b"\x00raw")]

    class Post(Spider):
        name = "post"

        async def start_requests(self):
            for req in requests:
                yield req

    client, http, browser = make_client(shells)
    engine = CrawlEngine(Post(), client=client, obey_robots=False, concurrency=1, queue_path=path, max_pages=1)
    await run(engine)
    if persist:                                                 # the rest comes back from the file
        engine.max_pages = None
        await run(engine)
    else:
        engine = CrawlEngine(Post(), client=client, obey_robots=False, concurrency=1)
        http.calls.clear()
        await run(engine)
    sent = [(c["method"], c.get("data"), c.get("json")) for c in http.calls]
    assert sent == [("POST", {"page": "1"}, None), ("POST", {"page": "2"}, None), ("POST", None, {"page": 1}),
                    ("POST", b"\x00raw", None)]
    assert browser.calls == []                                  # a JavaScript shell answering a POST is not re-fetched


def test_bytes_in_form_fields_survive_a_queue_file(tmp_path):
    path = str(tmp_path / "q.db")
    queue = RequestQueue(path)
    original = Request(f"{A}/f", data={"q": b"abc", "t": ["x", b"y"]})
    assert queue.add(original)
    with pytest.raises(ConfigError, match="UTF-8"):
        queue.add(Request(f"{A}/g", data={"q": b"\xff"}))
    assert queue.add(Request(f"{A}/g", data=b"\xff"))          # a bytes body is kept as it is
    queue.close()
    queue = RequestQueue(path)
    _, loaded = queue.pop()
    assert loaded.data == {"q": "abc", "t": ["x", "y"]} and loaded.fingerprint() == original.fingerprint()
    queue.close()


def test_an_iterator_body_is_turned_into_a_list():
    request = Request(A, data=(pair for pair in [("a", "1")]))
    assert request.data == [("a", "1")] and request.fingerprint() == Request(A, data=[("a", "1")]).fingerprint()
    assert Request(A, data={"a": "1"}.items()).data == [("a", "1")]


@pytest.mark.parametrize("bad", [{"data": {"q": b"\xff"}}, {"meta": {(1, 2): 3}}])
async def test_a_request_that_cannot_be_saved_is_skipped_alone(tmp_path, bad):
    def links(response):
        return [Request(f"{A}/bad", **bad), Request(f"{A}/good"), {"item": 1}] if response.url == f"{A}/1" else []

    client, _, _ = make_client()
    s = spider([f"{A}/1"], links)
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, queue_path=str(tmp_path / "q.db")))
    assert s.parsed == [f"{A}/1", f"{A}/good"] and (stats.invalid_requests, stats.failed, stats.items) == (1, 0, 1)


async def test_a_body_is_never_sent_to_a_browser_tier():
    client, http, browser = make_client()

    class Post(Spider):
        name = "post"

        async def start_requests(self):
            yield Request(f"{A}/api", data="x=1", tier=2)

    with pytest.raises(ConfigError, match="GET"):
        await run(CrawlEngine(Post(), client=client, obey_robots=False))
    await run(CrawlEngine(spider([f"{A}/get"]), client=client, obey_robots=False, tier=2))
    assert len(browser.calls) == 1 and http.calls == []


# ------------------------------------------------------------------ C6: resume and cancellation
async def test_resuming_a_finished_crawl_does_nothing_unless_a_fresh_start_is_asked_for(tmp_path):
    path = str(tmp_path / "q.db")
    client, http, _ = make_client()

    def make(**kw):
        return CrawlEngine(spider([f"{A}/1", f"{A}/2"]), client=client, obey_robots=False, queue_path=path, **kw)

    await run(make())
    stats = await run(make())
    assert stats.already_finished and stats.pages == 0 and len(http.calls) == 2
    stats = await run(make(resume=False))
    assert not stats.already_finished and stats.pages == 2 and len(http.calls) == 4


async def test_a_finished_crawl_still_fetches_start_urls_it_has_never_seen(tmp_path):
    path = str(tmp_path / "q.db")
    client, http, _ = make_client(lambda u, k: raw(u, "", 404) if u.endswith("sitemap.xml") else page(u))

    async def crawl(*urls):
        return await run(CrawlEngine(spider(urls), client=client, obey_robots=False, queue_path=path,
                                     start_from_sitemap=True))

    await crawl(f"{A}/1")
    http.calls.clear()
    stats = await crawl(f"{A}/1", f"{B}/2")
    assert http.urls == [f"{B}/sitemap.xml", f"{B}/2"] and not stats.already_finished
    http.calls.clear()
    stats = await crawl(f"{A}/1", f"{B}/2")
    assert http.calls == [] and stats.already_finished


async def test_retry_failed_refetches_failed_pages_but_not_blocked_ones(tmp_path):
    path = str(tmp_path / "q.db")
    down = [True]

    def respond(url, kw):
        if url.endswith("/blocked"):
            return page(url, status=403)
        return page(url, status=500 if down[0] and url.endswith("/flaky") else 200)

    client, http, _ = make_client(respond)

    def make(**kw):
        return CrawlEngine(spider([f"{A}/ok", f"{A}/flaky", f"{A}/blocked"]), client=client, obey_robots=False,
                           queue_path=path, block_pause_s=0, concurrency=1, **kw)

    assert (await run(make())).failed == 2
    down[0] = False
    assert (await run(make())).already_finished
    http.calls.clear()
    stats = await run(make(retry_failed=True))
    assert http.urls == [f"{A}/flaky"] and stats.pages == 1
    queue = RequestQueue(path)
    assert queue.counts() == {"done": 2, "failed": 1}          # the blocked page is still recorded as failed
    queue.close()


async def test_cancelling_during_a_fetch_leaves_the_request_pending(tmp_path):
    path = str(tmp_path / "q.db")
    hang = [True]

    async def respond(url, kw):
        if hang[0] and url.endswith("/slow"):
            await asyncio.sleep(60)
        return page(url)

    client, http, _ = make_client(respond)
    task = asyncio.create_task(CrawlEngine(spider([f"{A}/fast", f"{A}/slow"]), client=client, obey_robots=False,
                                           queue_path=path).run())
    while len(http.calls) < 2:
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    queue = RequestQueue(path)
    assert [r.url for _, r in [queue.pop()]] == [f"{A}/slow"] and not queue.has_unfinished()
    queue.close()
    hang[0] = False
    s = spider([])
    await run(CrawlEngine(s, client=client, obey_robots=False, queue_path=path))
    assert s.parsed == [f"{A}/slow"]


async def test_cancelling_while_a_page_is_parsed_finishes_that_page_once(tmp_path):
    path = str(tmp_path / "q.db")
    inside = asyncio.Event()
    parsed, items = [], []

    class Slow(Spider):
        name = "slow-parse"
        start_urls = [f"{A}/1"]

        async def parse(self, response, selector):
            parsed.append(response.url)
            yield {"n": 1}
            inside.set()
            await asyncio.sleep(0.05)
            yield {"n": 2}

    client, _, _ = make_client()
    task = asyncio.create_task(CrawlEngine(Slow(), client=client, obey_robots=False, queue_path=path,
                                           pipelines=[lambda i: items.append(i) or i]).run())
    await asyncio.wait_for(inside.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    stats = await run(CrawlEngine(Slow(), client=client, obey_robots=False, queue_path=path))
    assert parsed == [f"{A}/1"] and items == [{"n": 1}, {"n": 2}] and stats.already_finished


async def test_an_interrupted_start_loses_no_start_request(tmp_path):
    path = str(tmp_path / "q.db")
    interrupted = [True]

    class Seeds(Spider):
        name = "seeds"

        async def start_requests(self):
            yield Request(f"{A}/1")
            if interrupted[0]:
                raise KeyError("source went away")
            yield Request(f"{A}/2")

    client, http, _ = make_client()
    with pytest.raises(KeyError):
        await run(CrawlEngine(Seeds(), client=client, obey_robots=False, queue_path=path))
    interrupted[0] = False
    await run(CrawlEngine(Seeds(), client=client, obey_robots=False, queue_path=path))
    assert http.urls == [f"{A}/1", f"{A}/2"]


@pytest.mark.parametrize("extra", ["", ", tier TEXT, session TEXT"])
async def test_a_queue_file_of_an_older_version_loads(tmp_path, extra):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE requests (fp TEXT PRIMARY KEY, url TEXT, method TEXT, priority INTEGER, depth INTEGER, "
                f"callback TEXT, meta TEXT, headers TEXT, state TEXT, seq INTEGER, updated REAL{extra})")
    for seq, (name, state) in enumerate([("done", "done"), ("first", "pending"), ("second", "pending"), ("bad", "failed")]):
        url = f"{A}/{name}"
        con.execute("INSERT INTO requests (fp, url, method, priority, depth, callback, meta, headers, state, seq, updated) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (fingerprint(url), url, "GET", 0, 1, None, '{"k": 1}', "{}", state, seq, 0))
    con.commit()
    con.close()
    client, http, _ = make_client()
    s = spider([f"{A}/never"], lambda r: [Request(f"{A}/done"), Request(f"{A}/new")])
    await run(CrawlEngine(s, client=client, obey_robots=False, queue_path=path, concurrency=1, retry_failed=True))
    assert http.urls == [f"{A}/first", f"{A}/second", f"{A}/bad", f"{A}/new"]      # order kept, new ones after the old
    assert s.results[0].meta == {"k": 1}


# ------------------------------------------------------------------ everything together, at random
def random_site(rng):
    """A link graph over three sites with redirects and pages that fail a few times; returns it with the expected result."""
    hosts = [A, B, C]
    pages = [f"{rng.choice(hosts)}/p{i}" for i in range(rng.randint(12, 30))]
    links = {p: rng.sample(pages, rng.randint(0, 4)) for p in pages}
    redirects = {}
    for i in range(rng.randint(0, 4)):                      # an extra address that leads to a page
        source = f"{rng.choice(hosts)}/r{i}"
        redirects[source] = rng.choice(pages)
        links[rng.choice(pages)].append(source)
    starts = rng.sample(pages, 3)
    failures = {p: rng.randint(1, 2) for p in rng.sample(pages, len(pages) // 5)}
    reachable, todo = set(), list(starts)
    while todo:
        url = redirects.get(todo[-1], todo[-1])
        todo.pop()
        if url not in reachable:
            reachable.add(url)
            todo += links[url]
    return starts, links, redirects, failures, reachable


@pytest.mark.parametrize("seed", range(25))
async def test_random_graphs_with_failures_cancels_and_resumes_visit_every_page_once(tmp_path, seed):
    rng = random.Random(seed)
    starts, links, redirects, failures, reachable = random_site(rng)
    path = str(tmp_path / "q.db")
    parsed: list[str] = []
    fetches = [0]
    cancel_at = [0, None]

    async def respond(url, kw):
        fetches[0] += 1
        if fetches[0] == cancel_at[0]:
            cancel_at[1].cancel()
        for _ in range(rng.randint(0, 3)):
            await asyncio.sleep(0)
        target = redirects.get(url, url)
        if failures.get(target, 0) > 0:
            failures[target] -= 1
            if rng.random() < 0.5:
                raise OSError("connection reset")
            return page(url, status=500)
        return page(url, url, final=target)

    client, _, _ = make_client(respond)

    class Walk(Spider):
        name = "walk"
        start_urls = starts

        async def parse(self, response, selector):
            parsed.append(response.url)
            for link in links[response.url]:
                yield Request(link, priority=len(link) % 3)
                if rng.random() < 0.3:
                    await asyncio.sleep(0)

    def engine():
        return CrawlEngine(Walk(), client=client, obey_robots=False, queue_path=path, retry_failed=True,
                           concurrency=rng.randint(1, 5), per_domain_concurrency=rng.randint(1, 3),
                           max_pages=rng.choice([None, None, 7]))

    for attempt in range(200):
        cancel_at[0] = fetches[0] + rng.randint(1, 8) if attempt < 6 else 0
        task = cancel_at[1] = asyncio.create_task(engine().run())
        try:
            stats = await asyncio.wait_for(task, 20)
        except asyncio.CancelledError:
            continue
        if stats.already_finished:
            break
    assert sorted(parsed) == sorted(reachable)              # every reachable page, none twice


# ------------------------------------------------------------------ C7: dont_filter
@pytest.mark.parametrize("persist", [False, True])
async def test_every_dont_filter_request_is_fetched(tmp_path, persist):
    path = str(tmp_path / "q.db") if persist else None
    first = [True]

    def again(response):
        if response.url == f"{A}/start" and first:
            first.clear()
            return [Request(f"{A}/again", dont_filter=True) for _ in range(3)]
        return []

    client, http, _ = make_client()
    s = spider([f"{A}/start"], again)
    engine = CrawlEngine(s, client=client, obey_robots=False, concurrency=1, queue_path=path, max_pages=2)
    await run(engine)
    if not persist:                                      # a fresh run in memory
        first.append(True)
        s.parsed.clear()
        http.calls.clear()
    engine.max_pages = None                              # persisted: the other two come back from the file
    await run(engine)
    assert http.urls.count(f"{A}/again") == 3 and s.parsed.count(f"{A}/again") == 3


# ------------------------------------------------------------------ budget, depth, streaming, closing, storage
async def test_max_pages_is_exact_when_robots_disallows_links():
    def respond(url, kw):
        if url.endswith("robots.txt"):
            return raw(url, "User-agent: *\nDisallow: /no\n")
        return page(url, url)

    client, http, _ = make_client(respond)

    def links(r):
        return [Request(f"{A}/no{i}") for i in range(10)] + [Request(f"{A}/yes{i}") for i in range(10)]

    stats = await run(CrawlEngine(spider([f"{A}/"], links), client=client, max_pages=5, concurrency=2))
    assert stats.pages == 5 and stats.robots_blocked == 10

    def elsewhere_first(r):                     # disallowed links of an origin whose robots.txt is not loaded yet
        return [Request(f"{B}/no{i}") for i in range(10)] + [Request(f"{A}/yes{i}") for i in range(10)]

    stats = await run(CrawlEngine(spider([f"{A}/"], elsewhere_first), client=client, max_pages=5, concurrency=2))
    assert stats.pages == 5


async def test_an_engine_can_be_run_again():
    client, http, _ = make_client()
    engine = CrawlEngine(spider([f"{A}/1", f"{A}/2"]), client=client, obey_robots=False, max_pages=2)
    await run(engine)
    stats = await run(engine)
    assert stats.pages == 2 and len(http.calls) == 4


async def test_an_explicit_depth_from_a_callback_is_kept():
    def links(response):
        if response.url == f"{A}/1":
            return [Request(f"{A}/2")]
        if response.url == f"{A}/2":
            return [Request(f"{A}/reset", depth=0), Request(f"{A}/deeper")]
        return []

    client, http, _ = make_client()
    stats = await run(CrawlEngine(spider([f"{A}/1"], links), client=client, obey_robots=False, max_depth=1))
    assert http.urls == [f"{A}/1", f"{A}/2", f"{A}/reset"] and stats.filtered_depth == 1


async def test_cancelling_a_stream_consumer_leaves_no_task_behind():
    async def respond(url, kw):
        await asyncio.sleep(60)

    client, http, _ = make_client(respond)
    engine = CrawlEngine(spider([f"{A}/1"]), client=client, obey_robots=False)

    async def consume():
        return [item async for item in engine.stream()]

    task = asyncio.create_task(consume())
    while not http.calls:
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    await asyncio.sleep(0.01)
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []


class Sink(BaseStorage):
    def __init__(self, fail=()):
        self.fail, self.rows, self.closed, self.writes = set(fail), [], False, 0

    async def write(self, record):
        self.writes += 1
        if self.writes in self.fail:
            raise OSError("disk full")
        self.rows.append(record)

    async def write_batch(self, records):
        for r in records:
            await self.write(r)

    async def flush(self):
        pass

    async def close(self):
        self.closed = True


async def test_a_failed_write_is_counted_and_the_page_can_be_retried(tmp_path):
    path = str(tmp_path / "q.db")
    client, http, _ = make_client()
    sink = Sink(fail={2})

    def make(**kw):
        return CrawlEngine(spider([f"{A}/{i}" for i in range(3)], lambda r: [{"u": r.url}]), storage=sink,
                           client=client, obey_robots=False, queue_path=path, concurrency=1, **kw)

    stats = await run(make())
    assert (stats.items, stats.storage_errors, stats.failed, len(sink.rows)) == (2, 1, 1, 2)
    await run(make(retry_failed=True))
    assert [r["u"] for r in sink.rows] == [f"{A}/0", f"{A}/2", f"{A}/1"]


async def test_a_broken_storage_stops_the_crawl_and_keeps_the_rest_pending(tmp_path):
    path = str(tmp_path / "q.db")
    client, http, _ = make_client()
    sink = Sink(fail=range(1, 100))
    engine = CrawlEngine(spider([f"{A}/{i}" for i in range(40)], lambda r: [{"u": r.url}]), storage=sink, client=client,
                         obey_robots=False, queue_path=path, concurrency=1)
    with pytest.raises(OSError, match="disk full"):
        await run(engine)
    queue = RequestQueue(path)
    assert sink.closed and len(http.calls) == 5 and len(queue) == 35 and queue.counts()["failed"] == 5
    queue.close()


async def test_a_page_of_bad_items_does_not_stop_the_crawl_or_later_runs(tmp_path):
    class Picky(Sink):
        async def write(self, record):
            if record["u"].endswith("/0"):
                raise OSError("bad item")
            self.rows.append(record)

    path = str(tmp_path / "q.db")
    client, http, _ = make_client()
    sink = Picky()

    def make(**kw):
        return CrawlEngine(spider([f"{A}/{i}" for i in range(4)], lambda r: [{"u": r.url, "n": n} for n in range(6)]),
                           storage=sink, client=client, obey_robots=False, queue_path=path, concurrency=1, **kw)

    stats = await run(make())
    assert (stats.pages, stats.failed, stats.storage_errors, stats.items) == (4, 1, 6, 18)
    assert (await run(make())).already_finished
    stats = await run(make(retry_failed=True))
    assert (stats.pages, stats.failed, stats.storage_errors) == (1, 1, 6)


async def test_only_failed_pages_in_a_row_stop_the_crawl():
    client, http, _ = make_client()
    sink = Sink(fail={1, 2, 3, 4, 6, 7, 8, 9})          # four pages fail, one is stored, four fail
    s = spider([f"{A}/{i}" for i in range(9)], lambda r: [{"u": r.url}])
    stats = await run(CrawlEngine(s, storage=sink, client=client, obey_robots=False, concurrency=1))
    assert (stats.pages, stats.storage_errors, len(sink.rows)) == (9, 8, 1)


async def test_storage_is_closed_even_when_closing_the_client_fails(monkeypatch):
    import omniscrape.client as client_module

    monkeypatch.setattr(client_module, "create_fetcher", lambda name, **options: Fetcher())

    async def broken(self):
        raise RuntimeError("browser would not close")

    monkeypatch.setattr(client_module.OmniClient, "close", broken)
    sink = Sink()
    with pytest.raises(RuntimeError, match="would not close"):
        await run(CrawlEngine(spider([f"{A}/1"]), storage=sink, obey_robots=False))
    assert sink.closed


async def test_a_redirect_that_only_respells_the_host_stays_in_scope():
    client, _, _ = make_client(lambda url, kw: page(url, url, final="http://xn--bcher-kva.test/home"))
    s = spider(["http://b\u00fccher.test/"])
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, allowed_domains=["b\u00fccher.test"]))
    assert stats.pages == 1 and stats.filtered_offsite == 0


async def test_a_depth_set_on_the_request_object_is_kept():
    def links(response):
        if response.url != f"{A}/1":
            return []
        request = Request(f"{A}/2")
        request.depth = 7
        return [request]

    client, _, _ = make_client()
    s = spider([f"{A}/1"], links)
    stats = await run(CrawlEngine(s, client=client, obey_robots=False, max_depth=5))
    assert stats.filtered_depth == 1 and s.parsed == [f"{A}/1"]


def test_canonicalize_is_unchanged_for_queue_keys():
    assert canonicalize(f"{A}/x/?b=2&a=1&utm_source=z") == f"{A}/x?a=1&b=2"
