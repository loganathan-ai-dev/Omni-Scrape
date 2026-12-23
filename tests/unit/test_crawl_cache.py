"""CrawlCache: what is stored, what is served, and what must never be."""

import asyncio
import os
import random
import sqlite3

import pytest

from omniscrape.classifier.strategies import detected_block
from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.crawler.cache import CrawlCache
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult
from omniscrape.parsers.selector import Selector

URL = "https://a.example/p"
PAGE = "<html><head><title>T</title></head><body><a href='/q'>q</a></body></html>"
CHALLENGE = "<html><head><title>Just a moment...</title></head><body>challenge-platform cf_chl_opt</body></html>"


class Site:
    """Stands in for ``download``: answers with ``status`` / ``headers`` and 304 to a matching If-None-Match."""

    def __init__(self, html=PAGE, status=200, headers=None, tier=1):
        self.html, self.status, self.tier = html, status, tier
        self.headers = {"content-type": "text/html", "etag": '"v1"'} if headers is None else headers
        self.asked: list[dict] = []
        self.url = None

    async def __call__(self, more=None):
        self.asked.append(dict(more or {}))
        url = self.url or URL
        if (more or {}).get("If-None-Match") and more["If-None-Match"] == self.headers.get("etag"):
            return FetchResult(url=url, status_code=304, html="", headers={"etag": more["If-None-Match"]}, latency_ms=5)
        return FetchResult(url=url, status_code=self.status, html=self.html, headers=dict(self.headers),
                           fetcher_tier=self.tier)


@pytest.fixture
def cache(tmp_path):
    with CrawlCache(tmp_path / "c.db") as store:
        yield store


@pytest.fixture
def replay(tmp_path):
    with CrawlCache(tmp_path / "r.db", mode="replay") as store:
        yield store


def rows(cache):
    cache.close()
    if not os.path.exists(cache.path):
        return []
    with sqlite3.connect(cache.path) as conn:
        out = conn.execute("SELECT * FROM pages").fetchall()
    conn.close()
    return out


async def get(cache, site, url=URL, tier=None, variant=""):
    return await cache.fetch(Request(url), site, tier=tier, variant=variant)


async def test_revalidate_returns_the_stored_page_on_304(cache):
    site = Site()
    first = await get(cache, site)
    second = await get(cache, site)
    assert site.asked == [{}, {"If-None-Match": '"v1"'}]
    assert (first.unchanged, second.unchanged, second.from_cache) == (False, True, False)
    assert (second.status_code, second.html, second.url, second.latency_ms) == (200, PAGE, URL, 5)


async def test_last_modified_alone_is_enough(cache):
    site = Site(headers={"Last-Modified": "Mon, 01 Jan 2024 00:00:00 GMT"})
    await get(cache, site)
    await get(cache, site)
    assert site.asked[1] == {"If-Modified-Since": "Mon, 01 Jan 2024 00:00:00 GMT"}


async def test_a_restored_result_behaves_like_a_fresh_one(cache):
    site = Site()
    await get(cache, site)
    again = await get(cache, site)
    assert not detected_block(again) and again.ok and again._diagnosed
    again.meta["mine"] = 1                                  # a copy each time: the engine writes meta on it
    assert (await get(cache, site)).meta == {} and again is not await get(cache, site)
    assert again.headers["content-type"] == "text/html"
    assert Selector(again.html, url=again.url).css("a::attr(href)").getall() == ["/q"]


@pytest.mark.parametrize("headers", [{"content-type": "text/html"}, {"etag": '"x"', "Cache-Control": "private, no-store"},
                                     {"etag": '"x"', "Vary": "*"}])
async def test_revalidate_does_not_keep_pages_it_cannot_or_may_not(cache, headers):
    site = Site(headers=headers)
    await get(cache, site)
    again = await get(cache, site)
    assert site.asked == [{}, {}] and not again.unchanged and rows(cache) == []


async def test_a_page_that_loses_its_validator_is_forgotten(cache):
    site = Site()
    await get(cache, site)
    site.headers, site.html = {}, "<p>new</p>"
    assert (await get(cache, site)).html == "<p>new</p>" and rows(cache) == []


async def test_only_http_pages_are_revalidated(cache):
    await get(cache, Site(tier=2))
    assert rows(cache) == []


async def test_replay_keeps_browser_and_no_store_pages_and_asks_nothing(replay):
    site = Site(tier=2, headers={"Cache-Control": "no-store"})
    await get(replay, site)
    hit = await get(replay, site)
    assert len(site.asked) == 1 and hit.from_cache and hit.fetcher_tier == 2 and hit.html == PAGE and hit.latency_ms == 0


async def test_a_browser_page_is_downloaded_again_never_revalidated(tmp_path):
    with CrawlCache(tmp_path / "c.db", mode="replay") as store:
        await get(store, Site(tier=2))                              # has an ETag
    with CrawlCache(tmp_path / "c.db") as store:
        site = Site(tier=2)
        assert not (await get(store, site)).unchanged and site.asked == [{}]


async def test_revalidate_ignores_a_no_store_page_stored_by_replay(tmp_path):
    with CrawlCache(tmp_path / "c.db", mode="replay") as store:
        await get(store, Site(headers={"Cache-Control": "no-store", "etag": '"v1"'}))
    with CrawlCache(tmp_path / "c.db") as store:
        site = Site()
        await get(store, site)
        assert site.asked == [{}]


async def test_replay_max_age(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("omniscrape.crawler.cache.time.time", lambda: now[0])
    with CrawlCache(tmp_path / "c.db", mode="replay", max_age=60) as store:
        site = Site()
        await get(store, site)
        now[0] += 59
        assert (await get(store, site)).from_cache and len(site.asked) == 1
        now[0] += 2
        stale = await get(store, site)                      # too old: asked again, conditionally
        assert stale.unchanged and site.asked[1] == {"If-None-Match": '"v1"'}
        assert (await get(store, site)).from_cache          # the 304 made it fresh


@pytest.mark.parametrize("status,html", [(403, "denied"), (429, "slow down"), (500, "boom"), (206, "part"), (200, CHALLENGE)])
async def test_errors_and_blocks_are_never_stored_and_keep_the_good_page(replay, status, html):
    headers = {"content-type": "text/html", "cf-mitigated": "challenge"} if html == CHALLENGE else {}
    bad = Site(status=status, html=html, headers=headers)
    await get(replay, bad)
    assert rows(replay) == []


async def test_a_block_on_revalidation_is_returned_and_the_stored_page_stays(cache):
    await get(cache, Site())
    blocked = await get(cache, Site(status=403, html="denied", headers={}))
    assert blocked.status_code == 403 and not blocked.unchanged
    assert (await get(cache, Site())).unchanged


async def test_a_gone_page_is_dropped(cache):
    await get(cache, Site())
    await get(cache, Site(status=404, html="", headers={}))
    assert rows(cache) == []


async def test_unrendered_pages_are_not_kept(replay):
    class Unrendered(Site):
        async def __call__(self, more=None):
            result = await super().__call__(more)
            result.warnings.append("not rendered")
            return result

    await get(replay, Unrendered())
    assert rows(replay) == []


async def test_secrets_are_not_written(replay):
    headers = {"Set-Cookie": "sid=SECRET1", "X-Auth-Token": "SECRET2", "Proxy-Info": "SECRET3", "Via": "SECRET4",
               "content-type": "text/html"}
    class Cookies(Site):
        async def __call__(self, more=None):
            result = await super().__call__(more)
            result.cookies = {"sid": "SECRET5"}
            result._proxy = "http://u:SECRET6@p:8080"       # proxy-example
            return result

    await get(replay, Cookies(headers=headers))
    stored = repr(rows(replay))
    assert "SECRET" not in stored and "content-type" in stored
    hit = await get(replay, Site())
    assert hit.from_cache and hit.cookies == {} and hit.headers == {"content-type": "text/html"}


async def test_tier_and_variant_are_part_of_the_key(replay):
    keys = [{}, {"tier": 1}, {"tier": 2}, {"variant": "abc"}, {"variant": "def"}, {"tier": 1, "variant": "abc"}]
    for key in keys:
        assert not (await get(replay, Site(), **key)).from_cache
    for key in keys:
        assert (await get(replay, Site(), **key)).from_cache


async def test_the_url_is_keyed_as_it_is_sent(replay):
    await get(replay, Site(), "https://a.example/docs/?b=2&a=1#top")
    assert (await get(replay, Site(), " https://a.example/docs/?b=2&a=1#other ")).from_cache        # no fragment is sent
    # anything else may be another page, and its relative links resolve against its own address
    for other in ("https://a.example/docs?b=2&a=1", "https://a.example/docs/?a=1&b=2", "https://a.example//docs/?b=2&a=1",
                  "https://a.example/docs%2F?b=2&a=1"):
        assert not (await get(replay, Site(), other)).from_cache, other


async def test_a_hit_has_the_final_url_it_was_stored_with(replay):
    for asked, final in (("https://a.example/docs", "https://a.example/docs/"), ("https://a.example/x", "https://a.example/x")):
        site = Site()
        site.url = final
        await get(replay, site, asked)
        hit = await get(replay, Site(), asked)
        assert hit.from_cache and hit.url == final


async def test_a_page_downloaded_around_a_login_is_not_stored(replay):
    class Personal(Site):
        async def __call__(self, more=None):
            result = await super().__call__(more)
            result._cache_state = "personal"
            return result

    for status, headers in ((200, None), (404, {})):
        await get(replay, Personal(status=status, headers=headers))
    assert rows(replay) == []


async def test_a_personal_answer_changes_nothing_stored(cache):
    await get(cache, Site())
    before = rows(cache)

    class Personal(Site):
        async def __call__(self, more=None):
            result = await super().__call__(more)
            result._cache_state = "personal"
            return result

    for site in (Personal(), Personal(status=410, html="", headers={}), Personal(html="<p>mine</p>", headers={"etag": '"me"'})):
        await get(cache, site)
    assert rows(cache) == before


@pytest.mark.parametrize("name", ["sig", "code", "Key", "sid", "jwt", "ticket", "access_token", "X-Amz-Signature"])
async def test_secrets_in_an_address_are_not_written(replay, name):
    redirected = Site()
    redirected.url = f"https://a.example/land?{name}=SECRET1"
    await get(replay, redirected, "https://a.example/go")               # redirected to a secret: not stored at all
    assert rows(replay) == []
    asked = f"https://a.example/p?{name}=SECRET2"
    site = Site()
    site.url = asked
    await get(replay, site, asked)                                      # asked for by the caller: cached, but not written
    assert "SECRET" not in repr(rows(replay))
    hit = await get(replay, Site(), asked)
    assert hit.from_cache and hit.url == asked


async def test_ordinary_parameters_are_cached(replay):
    site = Site()
    site.url = "https://a.example/land?page=2&category=keys&codec=x"
    await get(replay, site, "https://a.example/go")
    assert (await get(replay, Site(), "https://a.example/go")).url == site.url


async def test_headers_with_addresses_or_tokens_are_not_written(replay):
    headers = {"Link": "</n?token=SECRET1>; rel=next", "Location": "/SECRET2", "Content-Location": "/SECRET3",
               "Refresh": "0; url=/SECRET4", "X-JWT-Assertion": "SECRET5", "content-type": "text/html"}
    await get(replay, Site(headers=headers))
    assert "SECRET" not in repr(rows(replay))


async def test_reopening_with_smaller_limits_gives_the_space_back(tmp_path):
    path = tmp_path / "c.db"
    with CrawlCache(path, mode="replay") as store:
        for i in range(60):
            text = "".join(random.Random(i).choices("0123456789abcdef", k=20_000))
            await get(store, Site(html=text), f"https://a.example/{i}")
    before = path.stat().st_size
    with CrawlCache(path, mode="replay", max_pages=5) as store:
        assert (await get(store, Site(), "https://a.example/59")).from_cache
    assert path.stat().st_size < before / 4 and len(rows(store)) == 5


async def test_password_urls_are_not_cached(replay):
    site = Site()
    for _ in range(2):
        await get(replay, site, "https://user:pw@a.example/")       # proxy-example
    assert len(site.asked) == 2 and rows(replay) == []


async def test_an_unrendered_shell_is_not_kept_when_rendering_is_automatic(replay):
    shell = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    await get(replay, Site(html=shell))
    assert rows(replay) == []
    await get(replay, Site(html=shell), tier=1)             # asked for over HTTP only: that is the answer
    assert len(rows(replay)) == 1


@pytest.mark.parametrize("broken", ["_get", "_put", "_touch", "_key", "_restore", "_entry"])
async def test_a_problem_in_the_cache_means_one_ordinary_download(cache, monkeypatch, broken):
    await get(cache, Site())

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(f"omniscrape.crawler.cache.{broken}" if broken in ("_key", "_restore") else
                        f"omniscrape.crawler.cache.CrawlCache.{broken}", boom)
    for status in (200, 304):
        site = Site() if status == 304 else Site(headers={"etag": '"v2"'}, html="<p>2</p>")
        result = await get(cache, site)
        assert result.status_code == 200 and len(site.asked) == 1


async def test_a_redirected_page_keeps_its_final_url(replay):
    site = Site()
    site.url = "https://a.example/final"
    await get(replay, site)
    assert (await get(replay, site)).url == "https://a.example/final"


async def test_a_304_from_another_redirect_target_is_fetched_again(cache):
    site = Site()
    await get(cache, site)
    site.url = "https://a.example/elsewhere"
    result = await get(cache, site)
    assert site.asked == [{}, {"If-None-Match": '"v1"'}, {}] and result.status_code == 200 and not result.unchanged


@pytest.mark.parametrize("limit", [{"max_pages": 2}, {"max_bytes": 1500}])
async def test_the_oldest_pages_are_removed_first(tmp_path, monkeypatch, limit):
    now = [0.0]
    monkeypatch.setattr("omniscrape.crawler.cache.time.time", lambda: now[0])
    page = "".join(random.Random(1).choices("0123456789abcdef", k=1000))      # about 600 bytes compressed
    with CrawlCache(tmp_path / "c.db", mode="replay", **limit) as store:
        for name in "abc":
            now[0] += 1
            await get(store, Site(html=page), f"https://a.example/{name}")
        kept = []
        for name in "cb":
            kept.append((await get(store, Site(), f"https://a.example/{name}")).from_cache)
        assert kept == [True, True] and len(rows(store)) == 2
        assert not (await get(store, Site(), "https://a.example/a")).from_cache


async def test_many_concurrent_requests(replay):
    urls = [f"https://a.example/{i}" for i in range(50)]
    await asyncio.gather(*(get(replay, Site(), u) for u in urls))
    assert all(r.from_cache for r in await asyncio.gather(*(get(replay, Site(), u) for u in urls)))


@pytest.mark.parametrize("content", [b"not a database at all " * 100, b"x", None], ids=["text", "tiny", "sqlite"])
async def test_a_foreign_file_is_never_changed(tmp_path, content):
    path = tmp_path / "other file #1 %20'.db"
    if content is None:                                     # somebody else's SQLite database
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE pages (key TEXT)")
        conn.commit()
        conn.close()
    else:
        path.write_bytes(content)
    before = path.read_bytes()
    with CrawlCache(path, mode="replay") as store:
        for _ in range(3):
            assert (await get(store, Site())).html == PAGE
    assert path.read_bytes() == before and sorted(p.name for p in tmp_path.iterdir()) == [path.name]


async def test_a_damaged_cache_is_never_changed(tmp_path):
    path = tmp_path / "c.db"
    with CrawlCache(path, mode="replay") as store:
        for i in range(30):
            await get(store, Site(html=f"<p>{i}</p>" * 50), f"https://a.example/{i}")
    data = bytearray(path.read_bytes())
    data[4096:8192] = b"\x55" * 4096
    path.write_bytes(data)
    with CrawlCache(path, mode="replay") as store:
        assert (await get(store, Site())).html == PAGE
        assert (await get(store, Site())).html == PAGE
    assert path.read_bytes() == bytes(data)


async def test_a_locked_cache_is_skipped_and_used_again_later(tmp_path, monkeypatch):
    path = tmp_path / "c.db"
    with CrawlCache(path, mode="replay", busy_timeout=0.05) as store:
        await get(store, Site())
        other = sqlite3.connect(path, isolation_level=None)
        other.execute("BEGIN EXCLUSIVE")
        try:
            assert (await get(store, Site(), "https://a.example/new")).html == PAGE   # the write is skipped
            site = Site()
            await get(store, site)                             # and so is the cache while it backs off
            assert len(site.asked) == 1
        finally:
            other.execute("ROLLBACK")
            other.close()
        monkeypatch.setattr(store, "_retry_at", 0.0)
        assert (await get(store, Site())).from_cache


async def test_the_folder_is_created_and_the_cache_reopens_after_close(tmp_path):
    store = CrawlCache(tmp_path / "deep" / "er" / "c.db", mode="replay")
    await get(store, Site())
    store.close()
    assert (await get(store, Site())).from_cache
    store.close()


def test_bad_settings():
    for kwargs in ({"mode": "fast"}, {"max_age": 1}, {"mode": "replay", "max_age": 0}, {"max_pages": 0}, {"max_bytes": 1.5}):
        with pytest.raises(ConfigError):
            CrawlCache("c.db", **kwargs)


async def test_the_engine_uses_it(tmp_path):
    class Client:
        def __init__(self):
            self.calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            return FetchResult(url=url, status_code=200, html=PAGE if url.endswith("/p") else "<p>q</p>",
                               headers={"content-type": "text/html"})

    class One(Spider):
        start_urls = [URL]

        async def parse(self, response, selector):
            yield {"url": response.url, "hit": response.from_cache}
            for href in selector.css("a::attr(href)").getall():
                yield Request(href)

    client = Client()
    with CrawlCache(tmp_path / "c.db", mode="replay") as store:
        for expected_hit in (False, True):
            engine = CrawlEngine(One(), client=client, cache=store, obey_robots=False, tier=1)
            items = [item async for item in engine.stream()]
            assert [(i["url"], i["hit"]) for i in items] == [(URL, expected_hit), ("https://a.example/q", expected_hit)]
    assert client.calls == 2 and engine.stats.cached == 2


@pytest.mark.parametrize("asked, ended", [
    ("http://a.example/p?key=shoes", "https://a.example/p/?key=shoes"),           # to https, with a slash: the usual redirects
    ("https://a.example/p?key=a b", "https://a.example/p?key=a%20b"),             # the HTTP client encodes it
])
async def test_a_page_that_keeps_its_query_is_cached_without_writing_it(replay, asked, ended):
    site = Site()
    site.url = ended
    await get(replay, site, asked)
    again = await get(replay, site, asked)
    assert again.from_cache and again.url == ended and len(site.asked) == 1
    assert "key=" not in str(rows(replay))


async def test_an_author_in_an_address_is_no_secret(replay):
    site = Site()
    site.url = "https://a.example/list?author=5"
    await get(replay, site, "https://a.example/by/5")
    assert (await get(replay, site, "https://a.example/by/5")).from_cache
    site.url = "https://a.example/list?authorization=5"
    await get(replay, site, "https://a.example/by/6")
    assert not (await get(replay, site, "https://a.example/by/6")).from_cache
