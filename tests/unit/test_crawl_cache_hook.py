"""``CrawlEngine(cache=...)``: the hook a crawl cache plugs into."""

import pytest

from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.models import FetchResult


class Client:
    def __init__(self, html="<p>fresh</p>"):
        self.calls, self.tiers, self.html = [], [], html

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs.get("headers")))
        self.tiers.append(kwargs.get("tier"))
        html = self.html if kwargs.get("tier") == 1 else "<p>rendered</p>"
        return FetchResult(url=url, status_code=200, html=html, headers={"content-type": "text/html"}, fetcher_tier=kwargs.get("tier"))

    async def close(self):
        pass


class Cache:
    def __init__(self, state):
        self.state, self.seen = state, []

    async def fetch(self, request, download, *, tier, variant):
        self.seen.append(request.url)
        self.asked = (tier, variant)
        if self.state == "fresh":
            return await download({"If-None-Match": "x"})
        result = FetchResult(url=request.url, status_code=200, html="<p>old</p>")
        result._cache_state = self.state
        return result


class One(Spider):
    name = "one"
    start_urls = ["https://a.example/1"]

    def __init__(self):
        self.pages = []

    async def parse(self, response, selector):
        self.pages.append((response.html, response.from_cache, response.unchanged))
        if False:
            yield None


async def crawl(state, spider=None, client=None, **options):
    client, cache, spider = client or Client(), Cache(state), spider or One()
    stats = await CrawlEngine(spider, client=client, cache=cache, **{"obey_robots": False, "tier": 1, **options}).run()
    return stats, client, cache, spider


async def test_a_hit_answers_without_a_request():
    stats, client, _, spider = await crawl("hit")
    assert client.calls == [] and spider.pages == [("<p>old</p>", True, False)]
    assert (stats.pages, stats.cached, stats.unchanged) == (1, 1, 0) and stats.to_dict()["cached"] == 1


async def test_unchanged_pages_are_counted_apart():
    stats, _, _, spider = await crawl("unchanged")
    assert spider.pages == [("<p>old</p>", False, True)] and (stats.cached, stats.unchanged) == (0, 1)


async def test_a_download_can_add_headers():
    stats, client, _, _ = await crawl("fresh")
    assert client.calls == [("https://a.example/1", {"If-None-Match": "x"})] and (stats.cached, stats.unchanged) == (0, 0)


async def test_requests_with_a_body_never_reach_the_cache():
    class Post(One):
        async def start_requests(self):
            yield Request("https://a.example/form", data={"a": "1"}, callback=self.parse)

    _, client, cache, _ = await crawl("hit", Post())
    assert cache.seen == [] and [u for u, _ in client.calls] == ["https://a.example/form"]


SHELL = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'


@pytest.mark.parametrize("session", [{"headers": {"Cookie": "a=1"}}, {"headers": {"authorization": "Bearer x"}},
                                     {"headers": {"Range": "bytes=0-9"}}, {"cookies": {"a": "1"}}])
async def test_personal_requests_never_reach_the_cache(session):
    class Private(One):
        sessions = {"me": session}
        default_session = "me"

    stats, client, cache, _ = await crawl("hit", Private())
    assert cache.seen == [] and len(client.calls) == 1 and stats.cached == 0


async def test_cookies_of_the_client_count_as_personal_too():
    client = Client()
    client.headers = {"COOKIE": "a=1"}
    _, _, cache, _ = await crawl("hit", client=client)
    assert cache.seen == []


async def test_the_cache_is_told_the_tier_and_the_headers_in_force():
    class German(One):
        sessions = {"de": {"headers": {"Accept-Language": "de"}, "tier": 2}}
        default_session = "de"

    plain = (await crawl("hit"))[2].asked
    german = (await crawl("hit", German()))[2].asked
    assert plain == (1, "") and german[0] == 2 and len(german[1]) == 64 and "de" != german[1]


async def test_validators_go_to_http_only():
    stats, client, _, spider = await crawl("fresh", client=Client(SHELL), tier=None)
    assert client.tiers == [1, 2] and [h for _, h in client.calls] == [{"If-None-Match": "x"}, None]
    assert spider.pages[0][0] == "<p>rendered</p>" and stats.browser_pages == 1
    _, client, _, _ = await crawl("fresh", tier=2)
    assert client.calls[0][1] is None


async def test_validators_replace_a_header_of_the_same_name():
    class Own(One):
        sessions = {"s": {"headers": {"if-none-match": "old", "X-A": "1"}}}
        default_session = "s"

    _, client, _, _ = await crawl("fresh", Own())
    assert client.calls[0][1] == {"X-A": "1", "If-None-Match": "x"}


async def test_a_hit_does_not_change_the_crawl_speed():
    class Slow(Cache):
        async def fetch(self, request, download, *, tier, variant):
            result = await super().fetch(request, download, tier=tier, variant=variant)
            result.latency_ms = 4000.0
            return result

    engine = CrawlEngine(One(), client=Client(), cache=Slow("hit"), obey_robots=False, tier=1, autothrottle=True, download_delay=0.01)
    await engine.run()
    assert engine.throttle.delay_of("a.example") == engine.throttle.start_delay       # not pulled towards 4 s


@pytest.mark.parametrize("form", [{"data": {"user": "me"}}, {"json": {"user": "me"}}])
async def test_after_a_sent_form_the_cache_is_not_asked(monkeypatch, form):
    from omniscrape import OmniClient

    async def chain(self, url, tier, **kwargs):
        return FetchResult(url=url, status_code=200, html="<p>fresh</p>", headers={"content-type": "text/html"}, fetcher_tier=1)

    monkeypatch.setattr(OmniClient, "_fetch_chain", chain)

    class Login(One):
        async def start_requests(self):
            yield Request("https://a.example/login", callback=self.then, **form)

        async def then(self, response, selector):
            yield Request("https://a.example/account")

    async with OmniClient() as client:
        assert (await crawl("hit", client=client))[2].seen            # nothing was sent yet
        stats, _, cache, _ = await crawl("hit", Login(), client=client)
        assert cache.seen == [] and stats.pages == 2
        assert (await crawl("hit", client=client))[2].seen == []      # the login lives in the client, not in the crawl


async def test_a_logged_in_browser_and_other_fetcher_settings_are_told_apart():
    client = Client()
    client.fetcher_options = {"browser": {"user_data_dir": "C:/profile"}}
    assert (await crawl("hit", client=client))[2].seen == []
    client.fetcher_options = {"http": {"impersonate": "safari"}}
    assert (await crawl("hit", client=client))[2].asked[1] not in ("", None)


async def test_the_proxy_and_default_headers_of_the_client_count():
    client = Client()
    client.proxy = "http://10.0.0.1:80"
    first = (await crawl("hit", client=client))[2].asked[1]
    client.proxy = "http://10.0.0.2:80"
    assert first and (await crawl("hit", client=client))[2].asked[1] != first
    client.fetcher_options = {"http": {"default_headers": {"Cookie": "a=1"}}}
    assert (await crawl("hit", client=client))[2].seen == []


async def test_a_page_downloaded_while_a_form_was_sent_is_marked_personal():
    class LogsInMeanwhile(Client):
        async def fetch(self, url, **kwargs):
            self._sent_body = True
            return await super().fetch(url, **kwargs)

    class Keeps(Cache):
        async def fetch(self, request, download, *, tier, variant):
            self.got = await download()
            return self.got

    cache = Keeps("fresh")
    stats = await CrawlEngine(One(), client=LogsInMeanwhile(), cache=cache, obey_robots=False, tier=1).run()
    assert cache.got._cache_state == "personal" and not cache.got.from_cache and stats.cached == 0


@pytest.mark.parametrize("options, form", [({}, False), ({"method": "head"}, False), ({"method": "PUT"}, True),
                                           ({"data": {"a": 1}}, True), ({"actions": [{"type": "scroll"}]}, False),
                                           ({"actions": [{"type": "click"}, {"type": "Fill", "text": "me"}]}, True)])
def test_what_counts_as_a_sent_form(options, form):
    from omniscrape.client import _sends_a_form

    assert _sends_a_form(options) is form
