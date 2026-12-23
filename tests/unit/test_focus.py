"""Focused crawling: ``CrawlEngine(focus=...)``, ``KeywordScorer`` and ``stop_after_matches``."""

import json
import pickle
import sqlite3

import pytest

from omniscrape.crawler import CrawlEngine, KeywordScorer, Link, LinkExtractor, Request, RequestQueue, Spider
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult
from omniscrape.parsers.selector import Selector

BASE = "https://shop.example"


class Site:
    """A fake client: ``pages`` maps a path to ``[(href, link text)]``; titles default to the path."""

    def __init__(self, pages, titles=None):
        self.pages, self.titles, self.fetched = pages, titles or {}, []

    async def fetch(self, url, **kwargs):
        path = url.removeprefix(BASE) or "/"
        self.fetched.append(path)
        anchors = "".join(f'<a href="{href}">{text}</a>' for href, text in self.pages.get(path, []))
        return FetchResult(url=url, status_code=200,
                           html=f"<title>{self.titles.get(path, path)}</title><body>{anchors}</body>")

    async def close(self):
        pass


class Follow(Spider):
    name = "follow"
    start_urls = [BASE + "/"]
    concurrency = 1

    async def parse(self, response, selector):
        for url in LinkExtractor().extract(selector, response.url):
            yield Request(url)


async def crawl(site, spider=None, **options):
    engine = CrawlEngine(spider or Follow(), client=site, obey_robots=False, tier=1, **options)
    stats = await engine.run()
    return stats


def plain(*paths):
    return [(path, "more") for path in paths]


# ----------------------------------------------------------------- the scorer
def test_address_is_decoded_split_into_words_and_case_insensitive():
    score = KeywordScorer("Wireless Headphones")
    assert score("https://x.example/p/WIRELESS-headphones-7") == 2
    assert score("https://x.example/search?q=wireless+headphone") == 2       # plural, query, "+"
    assert score("https://x.example/a%20wireless_mouse") == 1
    assert score("https://x.example/wirelessly") == 0                         # words, not substrings
    assert score("https://wireless-headphones.example/about") == 0            # the host says nothing about one page


@pytest.mark.parametrize("keyword, address", [
    ("наушники", "/catalog/%D0%9D%D0%B0%D1%83%D1%88%D0%BD%D0%B8%D0%BA%D0%B8"),   # Cyrillic, percent-encoded, capital
    ("耳机", "/item/%E6%97%A0%E7%BA%BF%E8%80%B3%E6%9C%BA"),                        # Chinese: no spaces between words
    ("हेडफोन", "/shop/नया-हेडफोन"),                                                   # Devanagari: vowel marks stay in the word
    ("ஒலி", "/shop/ஒலி-கருவி"),                                                       # Tamil
    ("Kopfhörer", "/kategorie/kopfhorer"),                                       # slugs drop the accents
    ("cafe", "/menu/Caf%C3%A9"),
])
def test_any_language(keyword, address):
    assert KeywordScorer(keyword)("https://x.example" + address) == 1


def test_link_text_counts_unless_switched_off():
    assert KeywordScorer("solar panel")("https://x.example/p/9", "Solar panels on sale") == 2
    assert KeywordScorer("solar panel", link_text=False)("https://x.example/p/9", "Solar panels on sale") == 0


def test_a_match_needs_every_word_of_one_keyword():
    scorer = KeywordScorer(["solar panel", "inverter"])
    assert scorer.matches("https://x.example/solar", "Panels for your roof")
    assert scorer.matches("https://x.example/p/1", "A small inverter")
    assert not scorer.matches("https://x.example/solar-eclipse", "The eclipse")


@pytest.mark.parametrize("focus", ["", "  ", [], ["!!"], [3], 7, b"solar"])
def test_bad_focus_is_a_config_error(focus):
    with pytest.raises(ConfigError):
        CrawlEngine(Follow(), focus=focus)


@pytest.mark.parametrize("options", [{"stop_after_matches": 2}, {"focus": "a", "stop_after_matches": 0},
                                     {"focus": "a", "stop_after_matches": True}])
def test_bad_stop_after_matches(options):
    with pytest.raises(ConfigError):
        CrawlEngine(Follow(), **options)


# ----------------------------------------------------------------- crawl order
SITE = {"/": plain("/a", "/b", "/solar-guide", "/c"), "/solar-guide": plain("/d", "/solar-panel"),
        "/solar-panel": plain("/e")}


async def test_without_focus_the_order_is_first_found_first_fetched():
    site = Site(SITE)
    await crawl(site)
    assert site.fetched == ["/", "/a", "/b", "/solar-guide", "/c", "/d", "/solar-panel", "/e"]


async def test_focus_takes_the_best_link_first_and_keeps_the_order_among_equals():
    site = Site(SITE)
    await crawl(site, focus="solar panel")
    assert site.fetched == ["/", "/solar-guide", "/solar-panel", "/a", "/b", "/c", "/d", "/e"]


async def test_link_text_from_the_extractor_is_used_and_meta_stays_the_callers():
    metas = []

    class Keep(Follow):
        async def parse(self, response, selector):
            metas.append(response.meta)
            async for request in super().parse(response, selector):
                yield request

    site = Site({"/": [("/p/1", "Garden hose"), ("/p/2", "<img alt='Solar panel'>"), ("/p/3", "Solar lamp")]})
    await crawl(site, Keep(), focus="solar panel")
    assert site.fetched == ["/", "/p/2", "/p/3", "/p/1"]
    assert metas == [{}, {}, {}, {}]


async def test_a_custom_scorer_sees_address_and_link_text():
    seen = []

    def longest(url, text):
        seen.append((url.removeprefix(BASE), text))
        return len(url)

    site = Site({"/": [("/aa", "two"), ("/aaaa", "four"), ("/aaa", "three")]})
    await crawl(site, focus=longest)
    assert site.fetched == ["/", "/aaaa", "/aaa", "/aa"]
    assert ("/aa", "two") in seen and ("/", "") in seen


async def test_nan_scores_count_as_zero():
    site = Site({"/": plain("/a", "/b")})
    await crawl(site, focus=lambda url, text: float("nan") if url.endswith("/a") else 1.0)
    assert site.fetched == ["/", "/b", "/a"]


async def test_the_spiders_priority_beats_the_score_and_plain_requests_are_scored():
    class Mixed(Follow):
        async def parse(self, response, selector):
            if response.url == BASE + "/":
                yield Request("/a")                                   # plain, relative
                yield Request("/solar")
                yield Request("/next-page", priority=1)
                yield Request("/last", priority=-1, dont_filter=True)
                yield Request("/solar-low", priority=-1)
                yield Request("/next-solar", priority=1)

    site = Site({})
    await crawl(site, Mixed(), focus="solar")
    assert site.fetched == ["/", "/next-solar", "/next-page", "/solar", "/a", "/solar-low", "/last"]


async def test_every_callback_and_on_blocked_requests_are_scored():
    class Two(Spider):
        name = "two"
        start_urls = [BASE + "/"]
        concurrency = 1

        async def parse(self, response, selector):
            yield Request("/listing", callback=self.listing)

        async def listing(self, response, selector):
            yield Request("/a", callback=self.listing)
            yield Request("/solar", callback=self.listing)

    site = Site({})
    await crawl(site, Two(), focus="solar")
    assert site.fetched == ["/", "/listing", "/solar", "/a"]


async def test_best_first_across_sites():
    """The scheduler keeps one heap per site: the best head of all sites is taken."""

    class Sites(Follow):
        start_urls = ["https://one.example/x", "https://two.example/solar", "https://one.example/solar-panel",
                      "https://two.example/y"]

    order = []

    class Client:
        async def fetch(self, url, **kwargs):
            order.append(url)
            return FetchResult(url=url, status_code=200, html="")

        async def close(self):
            pass

    await crawl(Client(), Sites(), focus="solar panel")
    assert order == ["https://one.example/solar-panel", "https://two.example/solar", "https://one.example/x",
                     "https://two.example/y"]


async def test_focus_keeps_links_beyond_max_pages_because_a_better_one_may_come():
    site = Site({"/": plain("/a", "/b", "/c", "/hub"), "/hub": plain("/solar")})
    stats = await crawl(site, focus="solar hub", max_pages=3)
    assert site.fetched == ["/", "/hub", "/solar"] and stats.filtered_budget == 0
    assert (await crawl(Site({"/": plain("/a", "/b", "/c")}), max_pages=2)).filtered_budget == 2      # unchanged without


# ----------------------------------------------------------------- stop_after_matches
async def test_stop_after_matches_ends_cleanly():
    site = Site({"/": plain("/solar-1", "/solar-2", "/solar-3", "/other")})
    stats = await crawl(site, focus="solar", stop_after_matches=2)
    assert site.fetched == ["/", "/solar-1", "/solar-2"]
    assert (stats.matches, stats.pages, stats.to_dict()["matches"]) == (2, 3, 2)


async def test_a_page_can_match_by_its_title():
    site = Site({"/": plain("/p1", "/p2", "/p3")}, titles={"/p1": "Solar\n  panel kit", "/p2": "Sunglasses"})
    stats = await crawl(site, focus="solar panel", stop_after_matches=1)
    assert site.fetched == ["/", "/p1"] and stats.matches == 1


async def test_stop_after_matches_leaves_the_rest_pending_for_a_resume(tmp_path):
    path = str(tmp_path / "queue.db")
    pages = {"/": plain("/a", "/solar-1", "/solar-2", "/b")}
    site = Site(pages)
    await crawl(site, focus="solar", stop_after_matches=1, queue_path=path)
    assert site.fetched == ["/", "/solar-1"]
    assert RequestQueue(path).counts() == {"done": 2, "pending": 3}
    again = Site(pages)
    await crawl(again, queue_path=path)                   # no focus now: the saved scores still order the queue
    assert again.fetched == ["/solar-2", "/a", "/b"]


# ----------------------------------------------------------------- the queue file
def test_priority_and_score_survive_a_saved_queue(tmp_path):
    path = str(tmp_path / "queue.db")
    queue = RequestQueue(path)
    for name, priority, score in [("a", 0, 0.0), ("b", 0, 2.0), ("c", 1, 0.0), ("d", 0, 1.0), ("e", 1, 3.0)]:
        request = Request(f"https://x.example/{name}", priority=priority)
        request._score = score
        queue.add(request)
    queue.close()
    loaded = RequestQueue(path)
    order = []
    while (item := loaded.pop()) is not None:
        order.append((item[1].url[-1], item[1].priority))
    assert order == [("e", 1), ("c", 1), ("b", 0), ("d", 0), ("a", 0)]


def test_a_queue_file_from_before_scores_loads(tmp_path):
    path = str(tmp_path / "queue.db")
    queue = RequestQueue(path)
    queue.add(Request("https://x.example/a"))
    queue.add(Request("https://x.example/b", priority=2))
    queue.close()
    old = sqlite3.connect(path)
    old.execute("ALTER TABLE requests DROP COLUMN score")
    old.commit()
    old.close()
    loaded = RequestQueue(path)
    assert [loaded.pop()[1].url[-1] for _ in range(2)] == ["b", "a"]


# ----------------------------------------------------------------- links
def test_links_are_plain_strings_that_remember_their_text():
    html = ('<a href="/x"><img src="i.png"></a><a href="/x/">The  X\n page</a><a href="/y" title="Y title"></a>'
            '<a href="/z" aria-label="Zed"><svg></svg></a><a href="/w"><img alt="W picture"></a><a href="/v">'
            + "v" * 500 + "</a>")
    links = LinkExtractor().extract(Selector(html), BASE + "/")
    assert links == [BASE + p for p in ("/x", "/y", "/z", "/w", "/v")] and isinstance(links[0], Link)
    assert [link.text for link in links[:4]] == ["The X page", "Y title", "Zed", "W picture"]
    assert len(links[4].text) == 200
    assert json.loads(json.dumps({"u": links[0]})) == {"u": BASE + "/x"}
    copy = pickle.loads(pickle.dumps(links[0]))
    assert (str(copy), copy.text) == (BASE + "/x", "The X page")
    request = Request(links[0])
    assert type(request.url) is str and request._link_text == "The X page" and request.meta == {}


@pytest.mark.parametrize("scorer", [lambda url, text: {}[url], lambda url, text: None, lambda url, text: "high"])
async def test_a_broken_scorer_costs_no_page_and_no_item(scorer):
    site = Site({"/": [("/a", "a"), ("/b", "b"), ("/c", "c")]})

    class Items(Follow):
        async def parse(self, response, selector):
            async for request in super().parse(response, selector):
                yield request
            yield {"url": response.url}

    stats = await crawl(site, Items(), focus=scorer)
    assert (stats.pages, stats.items, stats.failed, stats.matches) == (4, 4, 0, 0)


async def test_a_slow_site_with_better_links_leaves_a_worker_for_the_others():
    import asyncio

    order, release = [], asyncio.Event()

    class Client:
        async def fetch(self, url, **kwargs):
            order.append(url)
            if "slow" in url:
                await release.wait()
            elif "fast" in url:
                release.set()                        # never reached if the slow site holds every worker
            return FetchResult(url=url, status_code=200, html="<p>x</p>")

        async def close(self):
            pass

    class Two(Spider):
        name = "two"
        concurrency = 4
        start_urls = ["https://seed.example/"]

        async def parse(self, response, selector):
            if "seed" in response.url:
                for i in range(8):
                    yield Request(f"https://slow.example/shoe-{i}")
                yield Request("https://fast.example/page")

    stats = await asyncio.wait_for(crawl(Client(), Two(), focus="shoe"), 10)
    assert stats.pages == 10 and "https://fast.example/page" in order[:5]
