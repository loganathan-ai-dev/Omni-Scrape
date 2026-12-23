"""OmniScrape adapter. Uses only the public API; newer capabilities are used when available."""

import asyncio
import json
import os
from typing import Any, Optional
from urllib.parse import urlsplit

from benchmarks.adapters.base import ToolAdapter


class OmniScrapeAdapter(ToolAdapter):
    package = "omni-scraper"   # distribution name (the import name is omniscrape)

    def version(self) -> str:
        """Of the code that runs: this checkout goes first on the path, so the installed package's record may be older."""
        from omniscrape import __version__

        return __version__

    scrape_path = True
    suites = frozenset({"parse", "extract", "markdown", "adaptive", "render", "crawl", "live", "listing", "render_detect",
                        "defense_detect", "crawl_multi", "crawl_js", "crawl_resume", "crawl_focus", "crawl_proxy"})

    def __init__(self, isolate: bool = False):
        # render suite: isolate=False shares one browser context and reuses tabs (like the other tools'
        # sessions); isolate=True is OmniScrape's default: a fresh context per page.
        self.isolate = isolate

    def prepare(self) -> None:
        import omniscrape  # noqa: F401

    # -------------------------------------------------------------- parse
    def select_texts(self, html, selectors):
        from omniscrape.parsers.selector import Selector

        page = Selector(html)
        return [[el.text for el in page.css(sel)] for sel in selectors]

    # -------------------------------------------------------------- extract
    def extract(self, html: str, url: str, kind: str) -> dict[str, Any]:
        from omniscrape.client import build_scrape_result
        from omniscrape.models import FetchResult

        res = build_scrape_result(FetchResult(url=url, status_code=200, html=html), url)
        if kind == "product":
            p = res.product
            if p is None:
                return {"title": res.title or None}
            availability = p.availability
            if availability and "/" in availability:
                availability = availability.rsplit("/", 1)[-1]
            return {"title": p.title, "price": p.price, "currency": p.currency, "brand": p.brand, "sku": p.sku,
                    "rating": p.rating, "review_count": p.review_count, "availability": availability}
        a = res.article
        if a is None:
            return {"title": res.title or None}
        return {"title": a.title, "author": a.author, "published_date": a.published_date}

    # -------------------------------------------------------------- listing / render detection
    def listings(self, html: str, url: str) -> list[dict[str, Any]]:
        from omniscrape.extract.listings import extract_listings

        return extract_listings(html, url)

    def needs_js(self, html: str, url: str) -> bool:
        from omniscrape.classifier import detector

        decide = getattr(detector, "needs_rendering", None)     # the decision function added in Phase 3
        if decide is not None:
            return bool(decide(html).needs_js)
        return detector.looks_like_spa(html)

    # -------------------------------------------------------------- block detection
    def diagnose(self, status: int, headers: dict[str, str], body: str) -> dict[str, Any]:
        """Uses ``diagnose_block`` when the detector has it (it also says why), otherwise ``detect_defense``; and, when
        present, ``strategies.is_blocked`` on a ``FetchResult`` (the check the escalation logic really uses)."""
        from omniscrape.classifier import detector, strategies
        from omniscrape.models import FetchResult

        diagnose = getattr(detector, "diagnose_block", None)
        if diagnose is not None:
            info = diagnose(status, headers, body)
            system, kind, evidence = info.system, getattr(info, "kind", None), getattr(info, "evidence", None)
        else:
            system, kind, evidence = detector.detect_defense(status, headers, body), None, None
        out: dict[str, Any] = {"system": getattr(system, "value", str(system)), "kind": kind, "evidence": evidence,
                               "via": "diagnose_block" if diagnose is not None else "detect_defense", "is_blocked": None}
        checker = getattr(strategies, "is_blocked", None)
        if checker is not None:
            out["is_blocked"] = bool(checker(FetchResult(url="https://bench.local/", status_code=status, headers=headers, html=body)))
        return out

    # -------------------------------------------------------------- markdown
    def markdown(self, html: str, url: str) -> str:
        from omniscrape.normalizers import markdown as md

        if hasattr(md, "fit_markdown"):  # main-content markdown (added in Phase 3)
            return md.fit_markdown(html, url=url)
        return md.html_to_markdown(html)

    def scrape_markdown(self, html: str, url: str) -> dict[str, str]:
        """What ``scrape()`` returns for this page (no network): the page Markdown and the main-content Markdown."""
        from omniscrape.client import build_scrape_result
        from omniscrape.models import FetchResult

        res = build_scrape_result(FetchResult(url=url, status_code=200, html=html), url)
        return {"markdown": res.markdown or "", "fit_markdown": res.fit_markdown or "",
                "fit_method": str(res.metadata.get("fit_method", ""))}

    # -------------------------------------------------------------- adaptive
    def _page(self, html: str, url: str, storage_dir: str):
        from omniscrape.parsers.selector import Selector

        return Selector(html, url=url, adaptive=True, storage=f"{storage_dir}/omniscrape_fp.db")

    def adaptive_save(self, html, url, selectors, storage_dir):
        page = self._page(html, url, storage_dir)
        for name, sel in selectors.items():
            page.css(sel, identifier=name, auto_save=True)

    def adaptive_find(self, html, url, selectors, storage_dir) -> dict[str, Optional[str]]:
        page = self._page(html, url, storage_dir)
        out: dict[str, Optional[str]] = {}
        for name, sel in selectors.items():
            found = page.css(sel, identifier=name, adaptive=True)
            out[name] = found[0].text if found else None
        return out

    # -------------------------------------------------------------- render
    def render(self, urls, concurrency):
        from omniscrape import OmniClient

        # Extra tier-2 options for a measurement, e.g. OMNISCRAPE_BENCH_TIER2='{"new_headless": true}'. An environment variable,
        # because the suite runs this adapter in a worker subprocess that a monkeypatch in the parent never reaches.
        extra = json.loads(os.environ.get("OMNISCRAPE_BENCH_TIER2") or "{}")

        async def main():
            sem = asyncio.Semaphore(concurrency)
            async with OmniClient(retries=1, fetcher_options={2: {"isolate": self.isolate, **extra}}) as client:
                async def one(url):
                    async with sem:
                        try:
                            res = await client.fetch(url, tier=2)
                            return {"url": url, "status": res.status_code, "html": res.html}
                        except Exception as exc:
                            return {"url": url, "status": 0, "html": "", "error": str(exc)[:200]}

                return list(await asyncio.gather(*(one(u) for u in urls)))

        return asyncio.run(main())

    # -------------------------------------------------------------- crawls
    def _run_engine(self, start_urls, max_pages, concurrency, obey_robots=False, *, tier=1, follow=True,
                    keep_html=False, **engine_kwargs) -> list[dict[str, Any]]:
        """The engine as a user gets it, except the fetch tier, which is always named so that rows stay comparable
        whatever the engine's default is: 1 = plain HTTP (like the rivals in the HTTP suites), ``None`` = HTTP first and a
        browser only for pages that need one. Everything else not named here is OmniScrape's default."""
        from omniscrape.crawler.engine import CrawlEngine
        from omniscrape.crawler.links import LinkExtractor
        from omniscrape.crawler.spider import Request, Spider

        pages: list[dict[str, Any]] = []
        links = LinkExtractor(same_domain=True)
        urls = list(start_urls)

        class BenchSpider(Spider):
            name = "bench"

            async def parse(self, response, selector):
                titles = selector.css("title")
                page = {"url": response.url, "status": response.status_code,
                        "title": titles[0].text if titles else ""}
                if keep_html:
                    page["html"] = response.html
                pages.append(page)
                if not follow:
                    return
                for url in links.extract(selector, response.url):
                    yield Request(url=url)

        BenchSpider.start_urls = urls
        BenchSpider.concurrency = concurrency
        engine = CrawlEngine(BenchSpider(), obey_robots=obey_robots, max_pages=max_pages,
                             allowed_domains=sorted({urlsplit(u).netloc for u in urls}), tier=tier, **engine_kwargs)
        asyncio.run(engine.run())
        return pages

    def crawl(self, start_url, max_pages, concurrency, obey_robots, workdir):
        return self._run_engine([start_url], max_pages, concurrency, obey_robots)

    def crawl_sites(self, start_urls, max_pages, concurrency, per_domain, workdir):
        return self._run_engine(start_urls, max_pages, concurrency, per_domain_concurrency=per_domain)

    def crawl_js(self, start_url, max_pages, concurrency, workdir):
        return self._run_engine([start_url], max_pages, concurrency, keep_html=True, tier=None)

    def crawl_resumable(self, start_url, max_pages, concurrency, workdir):
        return self._run_engine([start_url], max_pages, concurrency, queue_path=os.path.join(workdir, "queue.db"))

    def crawl_focus(self, start_url, keywords, max_pages, concurrency, workdir):
        from omniscrape.crawler.scoring import KeywordScorer

        # Best first, judged by addresses only, like the rivals: link_text=False switches off the text of the links.
        return self._run_engine([start_url], max_pages, concurrency, focus=KeywordScorer(keywords, link_text=False))

    def crawl_proxy(self, urls, proxies, concurrency, attempts, workdir):
        from omniscrape import OmniClient
        from omniscrape.crawler.engine import CrawlEngine
        from omniscrape.crawler.spider import Spider
        from omniscrape.fetchers.pool import ProxyPoolManager

        pages: list[dict[str, Any]] = []

        class ProxySpider(Spider):
            name = "bench-proxy"

            async def parse(self, response, selector):
                pages.append({"url": response.url, "status": response.status_code})
                if False:
                    yield None

        ProxySpider.start_urls = list(urls)
        ProxySpider.concurrency = concurrency

        async def main() -> None:
            async with OmniClient(proxy_pool=ProxyPoolManager(list(proxies)), retries=attempts - 1, retry_delay=0.0,
                                  timeout=10.0) as client:
                await CrawlEngine(ProxySpider(), client=client, obey_robots=False, tier=1).run()

        asyncio.run(main())
        return pages
