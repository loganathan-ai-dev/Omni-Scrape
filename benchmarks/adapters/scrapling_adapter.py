"""Scrapling adapter: parser, adaptive selectors (auto_save/adaptive), rendering and Spider crawling.

Settings are the documented ones (see benchmarks/README.md): the Spider's default ``FetcherSession`` (curl_cffi) with no
download delay and logging off, ``AsyncStealthySession`` (its only browser session) with ``disable_resources``,
``crawldir`` checkpoints for resume, ``Request.priority`` for best-first and ``ProxyRotator`` for proxies.
"""

import logging
from typing import Any, Optional
from urllib.parse import urlsplit

from benchmarks.adapters.base import ToolAdapter


def _text(el: Any) -> str:
    root = getattr(el, "_root", None)
    if root is not None and hasattr(root, "text_content"):
        return root.text_content()
    return el.get_all_text(separator=" ")


def _browser_session(concurrency: int):
    from scrapling.fetchers import AsyncStealthySession

    return AsyncStealthySession(headless=True, max_pages=concurrency, disable_resources=True)


class ScraplingAdapter(ToolAdapter):
    package = "scrapling"
    suites = frozenset({"parse", "adaptive", "render", "crawl", "live", "crawl_multi", "crawl_js", "crawl_resume",
                        "crawl_focus", "crawl_proxy"})
    unsupported = {"markdown": "no main-content Markdown; its Markdown export is a whole-page markdownify conversion "
                               "behind the scrapling[rag] extra, which the locked environment does not have"}

    def prepare(self) -> None:
        from scrapling.parser import Selector  # noqa: F401

    def select_texts(self, html, selectors):
        from scrapling.parser import Selector

        page = Selector(html)
        return [[_text(el) for el in page.css(sel)] for sel in selectors]

    def _page(self, html: str, url: str, storage_dir: str):
        from scrapling.parser import Selector

        return Selector(html, url=url, adaptive=True,
                        storage_args={"storage_file": f"{storage_dir}/scrapling.db", "url": url})

    def adaptive_save(self, html, url, selectors, storage_dir):
        page = self._page(html, url, storage_dir)
        for name, sel in selectors.items():
            page.css(sel, identifier=name, auto_save=True)

    def adaptive_find(self, html, url, selectors, storage_dir) -> dict[str, Optional[str]]:
        page = self._page(html, url, storage_dir)
        out: dict[str, Optional[str]] = {}
        for name, sel in selectors.items():
            found = page.css(sel, identifier=name, adaptive=True)
            out[name] = _text(found[0]) if found else None
        return out

    def render(self, urls, concurrency):
        import asyncio

        async def main():
            sem = asyncio.Semaphore(concurrency)
            session = _browser_session(concurrency)
            await session.start()
            try:
                async def one(url):
                    async with sem:
                        try:
                            resp = await session.fetch(url)
                            return {"url": url, "status": resp.status, "html": str(resp.html_content)}
                        except Exception as exc:
                            return {"url": url, "status": 0, "html": "", "error": str(exc)[:200]}

                return list(await asyncio.gather(*(one(u) for u in urls)))
            finally:
                await session.close()

        return asyncio.run(main())

    # -------------------------------------------------------------- crawls
    def _run_spider(self, start_urls, max_pages, concurrency, obey_robots=False, *, per_domain=0, session=None,
                    priority=None, follow=True, keep_html=False, **spider_kwargs) -> list[dict[str, Any]]:
        from scrapling.spiders import Spider

        hosts = {urlsplit(u).netloc for u in start_urls}  # Scrapling compares host:port, so a bare hostname drops links
        pages: list[dict[str, Any]] = []
        urls = list(start_urls)
        scheduled = set(urls)

        class BenchSpider(Spider):
            name = "bench"
            allowed_domains = hosts
            robots_txt_obey = obey_robots
            concurrent_requests = concurrency
            concurrent_requests_per_domain = per_domain
            logging_level = logging.CRITICAL

            async def parse(self, response):
                page = {"url": str(response.url), "status": response.status,
                        "title": response.css("title::text").get() or ""}
                if keep_html:
                    page["html"] = str(response.html_content)
                pages.append(page)
                if not follow:
                    return
                for href in response.css("a::attr(href)").getall():
                    if not href or href.startswith("#"):
                        continue
                    target = response.urljoin(href.split("#")[0])
                    if urlsplit(target).netloc not in hosts or target in scheduled:
                        continue
                    if len(scheduled) < max_pages:
                        scheduled.add(target)  # hard cap on scheduled URLs
                        yield response.follow(target, priority=priority(target) if priority else 0)

        BenchSpider.start_urls = urls
        if session is not None:
            BenchSpider.configure_sessions = lambda self, manager: manager.add("default", session)
        BenchSpider(**spider_kwargs).start()
        return pages

    def crawl(self, start_url, max_pages, concurrency, obey_robots, workdir):
        return self._run_spider([start_url], max_pages, concurrency, obey_robots)

    def crawl_sites(self, start_urls, max_pages, concurrency, per_domain, workdir):
        return self._run_spider(start_urls, max_pages, concurrency, per_domain=per_domain)

    def crawl_js(self, start_url, max_pages, concurrency, workdir):
        return self._run_spider([start_url], max_pages, concurrency, session=_browser_session(concurrency),
                                keep_html=True)

    def crawl_resumable(self, start_url, max_pages, concurrency, workdir):
        # A checkpoint every 0.1 s: the default of 300 s would save nothing before the kill.
        return self._run_spider([start_url], max_pages, concurrency, crawldir=workdir, interval=0.1)

    def crawl_focus(self, start_url, keywords, max_pages, concurrency, workdir):
        return self._run_spider([start_url], max_pages, concurrency,
                                priority=lambda url: sum(k in url.lower() for k in keywords))

    def crawl_proxy(self, urls, proxies, concurrency, attempts, workdir):
        from scrapling.fetchers import FetcherSession, ProxyRotator

        session = FetcherSession(proxy_rotator=ProxyRotator(list(proxies)), retries=attempts, retry_delay=0, timeout=10)
        return self._run_spider(urls, len(urls), concurrency, session=session, follow=False)
