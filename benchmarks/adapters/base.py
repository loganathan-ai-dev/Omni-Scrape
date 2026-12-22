"""Uniform adapter interface. Each method is optional; ``suites`` declares what a tool supports."""

import re
from importlib import metadata
from typing import Any, Optional

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def html_title(html: str) -> str:
    m = TITLE_RE.search(html or "")
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


class ToolAdapter:
    name: str = "tool"
    package: str = ""  # distribution name used for the version string
    suites: frozenset[str] = frozenset()
    scrape_path: bool = False  # True when the tool can run its full scrape pipeline (see scrape_markdown)
    unsupported: dict[str, str] = {}   # suite -> why the tool cannot take part (shown instead of a score)

    def version(self) -> str:
        try:
            return metadata.version(self.package) if self.package else ""
        except metadata.PackageNotFoundError:
            return "unknown"

    def prepare(self) -> None:
        """Import heavy modules here so import cost is excluded from timings."""

    # parse suite: one list of element texts per selector
    def select_texts(self, html: str, selectors: list[str]) -> list[list[str]]:
        raise NotImplementedError

    # extract suite: zero-config field extraction; kind is "product" or "article"
    def extract(self, html: str, url: str, kind: str) -> dict[str, Any]:
        raise NotImplementedError

    # listing suite: zero-config repeated-item extraction; [{"title", "url", "price"?}, ...]
    def listings(self, html: str, url: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    # render_detect suite: True when the page needs JavaScript to show its content
    def needs_js(self, html: str, url: str) -> bool:
        raise NotImplementedError

    # defense_detect suite: {"system": DefenseSystem value, "kind": str | None, "evidence": str | None,
    # "is_blocked": bool | None} for one response
    def diagnose(self, status: int, headers: dict[str, str], body: str) -> dict[str, Any]:
        raise NotImplementedError

    # markdown suite
    def markdown(self, html: str, url: str) -> str:
        raise NotImplementedError

    # markdown suite, full pipeline: {"markdown": ..., "fit_markdown": ...} as the tool's own scrape() returns them
    def scrape_markdown(self, html: str, url: str) -> dict[str, str]:
        raise NotImplementedError

    # adaptive suite
    def adaptive_save(self, html: str, url: str, selectors: dict[str, str], storage_dir: str) -> None:
        raise NotImplementedError

    def adaptive_find(self, html: str, url: str, selectors: dict[str, str], storage_dir: str) -> dict[str, Optional[str]]:
        raise NotImplementedError

    # render suite: load JS-rendered pages in a browser; return [{"url", "status", "html"}]
    def render(self, urls: list[str], concurrency: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    # crawl + live suites: return [{"url", "status", "title"}]
    def crawl(self, start_url: str, max_pages: int, concurrency: int, obey_robots: bool, workdir: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    # crawl_multi: several sites in one crawl, at most ``per_domain`` requests in flight per site
    def crawl_sites(self, start_urls: list[str], max_pages: int, concurrency: int, per_domain: int,
                    workdir: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    # crawl_js: a whole-site crawl; [{"url", "html"}] with the HTML as the tool saw it (rendered if it rendered)
    def crawl_js(self, start_url: str, max_pages: int, concurrency: int, workdir: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    # crawl_resume: a whole-site crawl that saves its state under ``workdir`` and continues from it when there is one
    def crawl_resumable(self, start_url: str, max_pages: int, concurrency: int, workdir: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    # crawl_focus: a crawl that fetches pages about ``keywords`` first
    def crawl_focus(self, start_url: str, keywords: list[str], max_pages: int, concurrency: int,
                    workdir: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    # crawl_proxy: fetch every URL through the proxies ("http://user:pass@host:port"); [{"url", "status"}]
    def crawl_proxy(self, urls: list[str], proxies: list[str], concurrency: int, attempts: int,
                    workdir: str) -> list[dict[str, Any]]:
        raise NotImplementedError
