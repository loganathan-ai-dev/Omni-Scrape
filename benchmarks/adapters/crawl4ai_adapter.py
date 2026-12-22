"""Crawl4AI adapter: markdown generation (raw / pruned "fit"), rendering and deep crawling.

Settings are the fastest documented ones, never ours to the disadvantage of Crawl4AI (see benchmarks/README.md):

* crawls use ``AsyncHTTPCrawlerStrategy`` (no browser) and ``prefetch=True`` (HTML and links only);
* no rate limiter: ``arun_many``'s default dispatcher waits 0.1-0.4 s per domain and also stops starting pages while the
  whole machine uses 90% of its memory, which made its speed depend on what else was running;
* browser runs use ``text_mode`` and ``light_mode``.
"""

import asyncio
import json
import os
from typing import Any, Optional
from urllib.parse import unquote, urlsplit

from benchmarks.adapters.base import ToolAdapter, html_title


def _pages(results) -> list[dict[str, Any]]:
    return [{"url": r.url, "status": r.status_code or 0, "title": html_title(r.html or "")} for r in results]


def _browser_config():
    from crawl4ai import BrowserConfig

    return BrowserConfig(headless=True, verbose=False, text_mode=True, light_mode=True)


def _http_crawler():
    from crawl4ai import AsyncWebCrawler, BrowserConfig
    from crawl4ai.async_crawler_strategy import AsyncHTTPCrawlerStrategy

    return AsyncWebCrawler(crawler_strategy=AsyncHTTPCrawlerStrategy(), config=BrowserConfig(verbose=False))


def _dispatcher(concurrency: int):
    """``arun_many`` without the per-domain delay and without the machine-wide memory gate."""
    from crawl4ai.async_dispatcher import SemaphoreDispatcher

    return SemaphoreDispatcher(semaphore_count=concurrency, max_session_permit=concurrency, rate_limiter=None)


def _stream_dispatcher(concurrency: int):
    """The same for best-first crawling, which needs streaming (``SemaphoreDispatcher`` cannot stream)."""
    from crawl4ai.async_dispatcher import MemoryAdaptiveDispatcher

    return MemoryAdaptiveDispatcher(max_session_permit=concurrency, rate_limiter=None, memory_threshold_percent=101.0,
                                    critical_threshold_percent=101.0, recovery_threshold_percent=100.0)


def _run_config(strategy=None, obey_robots: bool = False, **kwargs):
    from crawl4ai import CacheMode, CrawlerRunConfig

    return CrawlerRunConfig(deep_crawl_strategy=strategy, check_robots_txt=obey_robots, cache_mode=CacheMode.BYPASS,
                            prefetch=True, verbose=False, **kwargs)


def _bfs(max_pages: int, concurrency: int, **kwargs):
    from crawl4ai.deep_crawling import BFSDeepCrawlStrategy

    return BFSDeepCrawlStrategy(max_depth=100, include_external=False, max_pages=max_pages,
                                dispatcher=_dispatcher(concurrency), **kwargs)


class Crawl4AIAdapter(ToolAdapter):
    package = "crawl4ai"
    suites = frozenset({"markdown", "render", "crawl", "crawl_multi", "crawl_js", "crawl_resume", "crawl_focus",
                        "crawl_proxy"})
    unsupported = {"parse": "no standalone parser or CSS/XPath selection API",
                   "adaptive": "no self-healing selectors"}

    def __init__(self, fit: bool = False):
        self.fit = fit
        self._scraper = None

    def prepare(self) -> None:
        from crawl4ai.content_filter_strategy import PruningContentFilter
        from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

        try:
            from crawl4ai import LXMLWebScrapingStrategy as Scraper
        except ImportError:  # older releases
            from crawl4ai.content_scraping_strategy import WebScrapingStrategy as Scraper
        self._scraper = Scraper()
        self._gen = DefaultMarkdownGenerator(content_filter=PruningContentFilter() if self.fit else None)

    def markdown(self, html: str, url: str) -> str:
        # Same pipeline as AsyncWebCrawler: scraping strategy -> cleaned_html -> markdown generator.
        scraped = self._scraper.scrap(url, html)
        cleaned = getattr(scraped, "cleaned_html", None) or (scraped.get("cleaned_html") if isinstance(scraped, dict) else html)
        result = self._gen.generate_markdown(input_html=cleaned, base_url=url)
        if self.fit:
            return result.fit_markdown or ""
        return result.raw_markdown or ""

    def render(self, urls, concurrency):
        from crawl4ai import AsyncWebCrawler, CacheMode, CrawlerRunConfig

        async def main():
            config = CrawlerRunConfig(cache_mode=CacheMode.BYPASS, verbose=False)
            async with AsyncWebCrawler(config=_browser_config()) as crawler:
                results = await crawler.arun_many(urls, config=config, dispatcher=_dispatcher(concurrency))
            return [{"url": r.url, "status": r.status_code or 0, "html": r.html or ""} for r in results]

        return asyncio.run(main())

    def crawl(self, start_url, max_pages, concurrency, obey_robots, workdir):
        async def main() -> list[dict[str, Any]]:
            config = _run_config(_bfs(max_pages, concurrency), obey_robots, max_retries=2)
            async with _http_crawler() as crawler:
                return _pages(await crawler.arun(start_url, config=config))

        return asyncio.run(main())

    def crawl_sites(self, start_urls, max_pages, concurrency, per_domain, workdir):
        # One deep crawl per site, run together: arun_many() with a deep crawl strategy would do the sites one by one.
        async def main() -> list[dict[str, Any]]:
            async with _http_crawler() as crawler:
                runs = [crawler.arun(url, config=_run_config(_bfs(max_pages, per_domain), max_retries=2))
                        for url in start_urls]
                return [page for results in await asyncio.gather(*runs) for page in _pages(results)]

        return asyncio.run(main())

    def crawl_js(self, start_url, max_pages, concurrency, workdir):
        from crawl4ai import AsyncWebCrawler

        async def main() -> list[dict[str, Any]]:
            async with AsyncWebCrawler(config=_browser_config()) as crawler:
                results = await crawler.arun(start_url, config=_run_config(_bfs(max_pages, concurrency)))
                return [{"url": r.url, "html": r.html or ""} for r in results]

        return asyncio.run(main())

    def crawl_resumable(self, start_url, max_pages, concurrency, workdir):
        state_path = os.path.join(workdir, "crawl4ai_state.json")
        state: Optional[dict[str, Any]] = None
        if os.path.exists(state_path):
            with open(state_path, encoding="utf-8") as f:
                state = json.load(f)

        async def save(current: dict[str, Any]) -> None:
            with open(state_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(current, f)
            os.replace(state_path + ".tmp", state_path)

        async def main() -> list[dict[str, Any]]:
            strategy = _bfs(max_pages, concurrency, resume_state=state, on_state_change=save)
            async with _http_crawler() as crawler:
                return _pages(await crawler.arun(start_url, config=_run_config(strategy, max_retries=2)))

        return asyncio.run(main())

    def crawl_focus(self, start_url, keywords, max_pages, concurrency, workdir):
        from crawl4ai.deep_crawling import BestFirstCrawlingStrategy
        from crawl4ai.deep_crawling.scorers import KeywordRelevanceScorer

        async def main() -> list[dict[str, Any]]:
            strategy = BestFirstCrawlingStrategy(max_depth=100, include_external=False, max_pages=max_pages,
                                                 url_scorer=KeywordRelevanceScorer(keywords=list(keywords)),
                                                 batch_size=concurrency, dispatcher=_stream_dispatcher(concurrency))
            async with _http_crawler() as crawler:
                return _pages(await crawler.arun(start_url, config=_run_config(strategy)))

        return asyncio.run(main())

    def crawl_proxy(self, urls, proxies, concurrency, attempts, workdir):
        from crawl4ai.async_configs import ProxyConfig

        parts = [urlsplit(p) for p in proxies]
        chain = [ProxyConfig(server=f"http://{p.hostname}:{p.port}", username=unquote(p.username or ""),
                             password=unquote(p.password or "")) for p in parts]

        async def main() -> list[dict[str, Any]]:
            # Their documented fallback: a list of proxies, tried in order. One config copy per page, because arun()
            # writes the proxy it is trying into the config it was given.
            config = _run_config(proxy_config=chain, max_retries=max(0, attempts // len(chain) - 1))
            gate = asyncio.Semaphore(concurrency)
            async with _http_crawler() as crawler:
                async def one(url: str) -> dict[str, Any]:
                    async with gate:
                        try:
                            result = await crawler.arun(url, config=config.clone())
                        except Exception:
                            return {"url": url, "status": 0}
                    return {"url": url, "status": result.status_code if result.success else 0}

                return list(await asyncio.gather(*(one(u) for u in urls)))

        return asyncio.run(main())
