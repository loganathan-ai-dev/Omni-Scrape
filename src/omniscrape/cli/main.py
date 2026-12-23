"""OmniScrape command line interface.

    omniscrape get URL [-f summary|json|markdown] [--css SELECTOR] [--tier N] ...
    omniscrape crawl URL --max-pages 100 -o items.jsonl [--resume] [--requests-per-minute N] [--block-pause S]
    omniscrape map URL [--search TERMS]
    omniscrape extract URL --schema schema.json
    omniscrape extract URL --json-schema schema.json --llm claude [--dry-run]
    omniscrape schema generate URL URL --json-schema schema.json --llm claude -o generated.json
    omniscrape shell [URL]
    omniscrape mcp [--transport stdio|http]
    omniscrape serve [--db PATH] [--host 127.0.0.1] [--port 8765]
    omniscrape session URL --save state.json [--engine auto|patchright|chromium] [--channel chrome]
    omniscrape get URL --state state.json --tier 3 [--engine patchright] [--headed]
"""

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from omniscrape._version import __version__
from omniscrape.cli.proxies_cmd import build_pool, proxies, proxy_options, with_pool
from omniscrape.cli.serve_cmd import serve

# Human-facing output (tables, spinners) goes to stderr so stdout carries only data and
# `omniscrape get -f json | jq` / `... > page.md` stay clean.
console = Console(stderr=True)

_HEADER_HELP = "Extra request header 'Name: value' (repeatable)"
NEWLINE = chr(10)


def _parse_headers(values: tuple[str, ...]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in values:
        name, sep, value = item.partition(":")
        if not sep or not name.strip():
            raise click.BadParameter(f"expected 'Name: value', got {item!r}", param_hint="--header")
        headers[name.strip()] = value.strip()
    return headers


def _fetch_options(tier: Optional[int], stealth: bool, proxy: Optional[str], header: tuple[str, ...],
                   timeout: float, wait_for: Optional[str], impersonate: Optional[str] = None,
                   http_version: Optional[str] = None, engine: Optional[str] = None, headed: bool = False,
                   state: Optional[str] = None) -> dict[str, Any]:
    if stealth:
        console.print("[bold yellow]note:[/bold yellow] --stealth is deprecated and has no effect: a blocked page is no longer "
                      "re-fetched with the stealth tier. Use --tier 3 to select the stealth tier explicitly.")
    opts: dict[str, Any] = {"tier": tier, "proxy": proxy, "headers": _parse_headers(header) or None, "timeout": timeout}
    if wait_for:
        opts["wait_for"] = wait_for
    if impersonate:
        opts["impersonate"] = impersonate
    if http_version:
        opts["http_version"] = http_version
    if state:
        opts["state"] = state
    if engine and tier != 3:
        console.print(f"[bold yellow]warning:[/bold yellow] --engine {escape(engine)} only applies to the stealth tier; add "
                      "--tier 3, otherwise it is ignored")
    # per-tier constructor options of the browser tiers: --headed shows the window, --engine picks the stealth engine
    per_tier: dict[int, dict[str, Any]] = {}
    if headed:
        per_tier[2] = {"headless": False}
        per_tier[3] = {"headless": False}
    if engine and engine != "auto":
        per_tier[3] = {**per_tier.get(3, {}), "engine": engine}
    if per_tier:
        opts["fetcher_options"] = per_tier
    return opts


def _print_advice(url: str, final_url: str, status: int, html: str, block_reason: Optional[str],
                  state: Optional[str]) -> None:
    """One stderr line when a fetch ended restricted: what can legitimately be done next. Never changes stdout."""
    words = (block_reason or "").split(":")[0].split()
    kind = words[1] if len(words) > 1 else ""
    if not (kind or status in (401, 403, 429, 999) or state):
        return
    from omniscrape.classifier.detector import assess_response, detect_auth_expiry
    from omniscrape.fetchers.state import load_storage_state, matching_state_cookies
    from omniscrape.models import FetchResult
    from omniscrape.recovery import RecoveryAdvisor, RecoveryCatalog

    has_state = bool(state and matching_state_cookies(load_storage_state(state)["cookies"], url))
    subject: Any
    if has_state and detect_auth_expiry(FetchResult(url=final_url, status_code=status, html=html), url, True):
        subject = "auth_expired"
    elif kind == "rate_limit" or status == 429:
        subject = "rate_limited"
    elif kind == "block" or (not kind and status in (403, 999)):
        subject = assess_response(403, {}, "")          # an access denial
    elif kind:
        subject = "blocked"                             # a challenge or CAPTCHA
    elif status == 401:
        subject = "auth_required"
    else:
        return
    advice = RecoveryAdvisor(RecoveryCatalog.from_env()).recommend(subject, url, has_state=has_state)
    line = f"recommended: {advice.primary.value}"
    if advice.alternatives:
        line += f" (alternatives: {', '.join(a.value for a in advice.alternatives)})"
    links = [advice.details.get("official_api", {}).get("docs_url"),
             advice.details.get("site_owner", {}).get("contact_url")]
    if advice.primary.value == "reauthenticate":
        links.append(advice.details.get("session_command"))
    line += "".join(f"; {link}" for link in links if link)
    console.print(f"[yellow]{escape(line)}[/yellow]", highlight=False, soft_wrap=True)


def _fail(message: str) -> "click.exceptions.Exit":
    console.print(f"[bold red]error:[/bold red] {escape(message)}")     # a message may hold [extra] or other markup-like text
    return click.exceptions.Exit(1)


def _emit(text: str, output: Optional[str]) -> None:
    if output:
        Path(output).write_text(text, encoding="utf-8")
        console.print(f"[green]wrote[/green] {output}")
    else:
        click.echo(text)


def _run(coro):
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        raise click.exceptions.Exit(130)
    except click.exceptions.Exit:
        raise
    except Exception as exc:  # network errors, bad URLs, missing extras: show a message, not a traceback
        raise _fail(f"{type(exc).__name__}: {exc}")


_common_fetch_options = [
    click.option("--tier", "-t", type=int, default=None, help="Force fetcher tier (1 HTTP, 2 browser, 3 stealth)"),
    click.option("--stealth", is_flag=True, help="Deprecated, has no effect (use --tier 3 for the stealth browser tier)"),
    click.option("--proxy", default=None, help="One proxy: http://user:pass@host:8080 or host:port:user:pass"),
    click.option("--header", "-H", multiple=True, help=_HEADER_HELP),
    click.option("--timeout", type=click.FloatRange(min=0, min_open=True), default=30.0, show_default=True,
                 help="Request timeout in seconds (a positive number)"),
    click.option("--wait-for", default=None, help="CSS selector to wait for (browser tiers)"),
    click.option("--impersonate", default=None,
                 help="Browser profile for the HTTP tier: chrome, edge, safari, firefox, chrome_android, safari_ios"),
    click.option("--http-version", type=click.Choice(["1.1", "2", "3"]), default=None,
                 help="HTTP version for the HTTP tier (3 = HTTP/3)"),
    click.option("--engine", type=click.Choice(["auto", "patchright", "camoufox", "chromium"]), default=None,
                 help="Stealth tier engine (default auto: patchright if installed)"),
    click.option("--headed", is_flag=True, help="Show the browser window for the browser tiers (needs a display)"),
    click.option("--state", default=None, type=click.Path(dir_okay=False),
                 help="Session file from `omniscrape session` (login cookies; keep it private)"),
]


def _with_fetch_options(fn):
    for opt in reversed(_common_fetch_options):
        fn = opt(fn)
    return fn


@click.group()
@click.version_option(__version__, prog_name="omniscrape")
def cli():
    """OmniScrape: adaptive web scraping for Python."""
    # Pages contain any script; a redirected stdout on Windows defaults to cp1252 and would crash on them.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


# ------------------------------------------------------------------------------------------ get
_FORMATS = ["summary", "json", "markdown", "fit", "html", "text"]
_EXT_FORMAT = {".json": "json", ".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html",
               ".txt": "text"}


def _resolve_format(fmt: Optional[str], output: Optional[str]) -> str:
    """Explicit ``-f`` wins; otherwise the ``-o`` file extension picks the format; otherwise a summary table."""
    if fmt:
        return fmt
    if output:
        return _EXT_FORMAT.get(Path(output).suffix.lower(), "summary")
    return "summary"


def _summary_table(result: Any) -> Table:
    table = Table(title=f"Scrape Result: {result.title or result.url}")
    table.add_column("Property", style="cyan")
    table.add_column("Value", style="magenta")
    table.add_row("Status", str(result.status_code))
    table.add_row("Page type", result.content_type)
    table.add_row("Latency", f"{result.latency_ms:.1f}ms")
    table.add_row("Fetcher Tier", f"Tier {result.fetcher_tier}")
    for warning in result.metadata.get("warnings", []):
        table.add_row("Warning", warning)
    if result.metadata.get("block_reason"):
        table.add_row("Blocked", str(result.metadata["block_reason"]))
    if result.product:
        table.add_row("Product Title", result.product.title)
        table.add_row("Price", f"{result.product.price} {result.product.currency}")
        table.add_row("Availability", str(result.product.availability))
    if result.article:
        table.add_row("Article Headline", result.article.title)
        table.add_row("Author", str(result.article.author))
    ents = result.entities
    if ents.recipe:
        table.add_row("Recipe", f"{ents.recipe.title} ({len(ents.recipe.ingredients)} ingredients)")
    for job in ents.jobs[:3]:
        table.add_row("Job", f"{job.title} at {job.company or 'unknown company'}")
    for event in ents.events[:3]:
        table.add_row("Event", f"{event.title} ({event.start_date or 'date unknown'})")
    if ents.rating is not None:
        table.add_row("Rating", f"{ents.rating} ({ents.rating_count or 0} ratings, {len(ents.reviews)} reviews)")
    if ents.faq:
        table.add_row("FAQ", f"{len(ents.faq)} questions")
    if ents.organization and (ents.organization.emails or ents.organization.phones):
        org = ents.organization
        table.add_row("Contact", ", ".join(org.emails[:2] + org.phones[:2]))
    if ents.breadcrumbs:
        table.add_row("Breadcrumbs", " > ".join(c.name for c in ents.breadcrumbs))
    if ents.next_page:
        table.add_row("Next page", ents.next_page)
    if ents.tables:
        table.add_row("Tables", str(len(ents.tables)))
    table.add_row("Links", str(len(result.links)))
    return table


def _output_result(result: Any, fmt: str, output: Optional[str], css: Optional[str]) -> None:
    if css:
        from omniscrape.parsers.selector import Selector

        found = Selector(result.html, url=result.url).css(css)
        # `::text` / `::attr()` selectors yield strings; element selectors yield Elements.
        _emit(NEWLINE.join(el if isinstance(el, str) else el.text for el in found), output)
        if not found:
            raise _fail(f"selector {css!r} matched nothing")
        return
    if fmt == "json":
        _emit(json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False), output)
    elif fmt == "markdown":
        _emit(result.markdown, output)
    elif fmt == "fit":
        _emit(result.fit_markdown, output)
    elif fmt == "html":
        _emit(result.html, output)
    elif fmt == "text":
        from omniscrape.content import extract_main

        _emit(extract_main(result.html, result.url).text, output)
    elif output:
        raise _fail("with --output use -f json/markdown/html/text, or a .json/.md/.html/.txt file name")
    else:
        console.print(_summary_table(result))


@cli.command()
@click.argument("url")
@click.option("--format", "-f", "fmt", type=click.Choice(_FORMATS), default=None,
              help="Output format (default: from the --output extension, else summary)")
@click.option("--css", "-s", default=None, help="CSS selector; print the matching elements' text instead")
@click.option("--output", "-o", default=None, type=click.Path(dir_okay=False),
              help="Write output to a file; .json/.md/.html/.txt choose the format")
@_with_fetch_options
@proxy_options
def get(url: str, fmt: Optional[str], css: Optional[str], output: Optional[str], tier, stealth, proxy, header,
        timeout, wait_for, impersonate, http_version, engine, headed, state, proxies_file, proxy_strategy):
    """Scrape and extract data from a single URL."""
    import omniscrape

    pool = build_pool(proxies_file, proxy_strategy, proxy)
    opts = _fetch_options(tier, stealth, proxy, header, timeout, wait_for, impersonate, http_version, engine, headed, state)

    async def _go():
        with console.status(f"[bold green]Scraping {url}..."):
            if pool is not None:
                return await with_pool(pool, "scrape", url, opts)
            return await omniscrape.scrape(url, **opts)

    page = _run(_go())
    _print_advice(url, page._final_url or page.url, page.status_code, page.html, page.metadata.get("block_reason"), state)
    _output_result(page, _resolve_format(fmt, output), output, css)


# ------------------------------------------------------------------------------------------ curl
@cli.command("curl")
@click.argument("command")
@click.option("--format", "-f", "fmt", type=click.Choice(_FORMATS), default=None,
              help="Output format (default: from the --output extension, else summary)")
@click.option("--css", "-s", default=None, help="CSS selector; print the matching elements' text instead")
@click.option("--output", "-o", default=None, type=click.Path(dir_okay=False), help="Write output to a file")
@click.option("--tier", "-t", type=int, default=1, show_default=True, help="Fetcher tier to replay with")
@click.option("--impersonate", default=None, help="Browser profile, e.g. chrome, safari, firefox, edge")
def curl_cmd(command: str, fmt: Optional[str], css: Optional[str], output: Optional[str], tier: int,
             impersonate: Optional[str]):
    """Replay a curl command (e.g. a browser's "Copy as cURL") and extract the response.

    Pass the whole command as one quoted argument: omniscrape curl "curl 'https://x' -H 'Accept: ...'"
    """
    from omniscrape.client import build_scrape_result
    from omniscrape.curl import fetch_curl

    overrides: dict[str, Any] = {"tier": tier}
    if impersonate:
        overrides["impersonate"] = impersonate

    async def _go():
        with console.status("[bold green]Replaying curl command..."):
            return await fetch_curl(command, **overrides)

    _output_result(build_scrape_result(_run(_go())), _resolve_format(fmt, output), output, css)


# ---------------------------------------------------------------------------------------- crawl
def _parse_size(ctx: Any, param: Any, value: Optional[str]) -> Optional[int]:
    """``500MB``, ``1.5GB``, ``2GiB`` or a number of bytes. MB and GB are powers of 1000, as providers bill."""
    if value is None:
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:([KMGT])(I?)B?|B)?\s*", value, re.IGNORECASE)
    size = 0
    if match:
        number, unit, binary = match.groups()
        size = int(float(number) * (1024 if binary else 1000) ** (" KMGT".index(unit.upper()) if unit else 0))
    if size < 1:
        raise click.BadParameter(f"not a size: {value!r} (examples: 500MB, 1.5GB)")
    return size


@cli.command()
@click.argument("url")
@click.option("--max-pages", type=int, default=50, show_default=True, help="Stop after this many pages")
@click.option("--depth", "max_depth", type=int, default=None, help="Maximum link depth from the start URL")
@click.option("--concurrency", "-c", type=int, default=5, show_default=True)
@click.option("--delay", type=float, default=0.0, show_default=True, help="Seconds between requests per domain")
@click.option("--output", "-o", default="omniscrape-items.jsonl", show_default=True,
              type=click.Path(dir_okay=False), help="Output file: .jsonl, .csv, .xml or .duckdb")
@click.option("--markdown-dir", default=None, type=click.Path(file_okay=False),
              help="Also write every page as a Markdown file into this folder")
@click.option("--cache", "cache_file", default=None, type=click.Path(dir_okay=False),
              help="Remember pages in this file: the next crawl downloads only the changed ones")
@click.option("--cache-mode", type=click.Choice(["revalidate", "replay"]), default="revalidate", show_default=True,
              help="With --cache. revalidate: ask the site whether a page changed; replay (development): answer from the file")
@click.option("--allow", default=None, help="Only follow URLs matching this regex")
@click.option("--deny", default=None, help="Never follow URLs matching this regex")
@click.option("--resume/--no-resume", default=False,
              help="Persist the queue and resume an interrupted crawl (appends to --output)")
@click.option("--append", is_flag=True, help="Append to an existing --output instead of replacing it")
@click.option("--no-robots", is_flag=True, help="Do not obey robots.txt (only for sites you own or may crawl)")
@click.option("--sitemap", is_flag=True, help="Also seed the queue from the site's sitemaps")
@click.option("--tier", "-t", type=int, default=None,
              help="Fetcher tier for every page (default: HTTP, and a browser for client-rendered pages; 1 = HTTP only)")
@click.option("--max-browser-pages", type=click.IntRange(min=0), default=None,
              help="Render at most this many pages in a browser (0 disables; default: no limit)")
@click.option("--retry-failed", is_flag=True,
              help="Resume the saved crawl and fetch its failed pages again (implies --resume)")
@click.option("--requests-per-minute", type=click.IntRange(min=1), default=None,
              help="At most this many requests per minute per domain (sliding window; default: no limit)")
@click.option("--block-pause", type=click.FloatRange(min=0, max=60), default=30.0, show_default=True,
              help="Seconds to pause a domain after a challenge / access-denied page (0 disables; at most 60)")
@click.option("--db", "defense_db", default=None, type=click.Path(dir_okay=False),
              help="Record sanitised fetch outcomes (monitoring) in this SQLite file")
@click.option("--focus", multiple=True, metavar="KEYWORDS",
              help="Visit the most relevant links first: keywords, comma-separated or the option repeated")
@click.option("--stop-after-matches", type=click.IntRange(min=1), default=None,
              help="With --focus: stop once this many pages match")
@click.option("--proxy-data-limit", metavar="SIZE", default=None, callback=_parse_size,
              help="With --proxies: stop once this much data went through them (e.g. 500MB, 1.5GB)")
@proxy_options
def crawl(url: str, max_pages: int, max_depth: Optional[int], concurrency: int, delay: float, output: str,
          markdown_dir: Optional[str], cache_file: Optional[str], cache_mode: str,
          allow: Optional[str], deny: Optional[str], resume: bool, append: bool, no_robots: bool, sitemap: bool,
          tier: Optional[int], max_browser_pages: Optional[int], retry_failed: bool,
          requests_per_minute: Optional[int], block_pause: float, defense_db: Optional[str],
          focus: tuple[str, ...], stop_after_matches: Optional[int], proxy_data_limit: Optional[int],
          proxies_file: Optional[str], proxy_strategy: str):
    """Crawl a site from URL, extracting each page, and save items to a file."""
    from urllib.parse import urlsplit

    from omniscrape.client import OmniClient, build_scrape_result
    from omniscrape.crawler import CrawlEngine, LinkExtractor, Request, Spider
    from omniscrape.storage import BaseStorage, CSVStorage, DuckDBStorage, JSONLStorage, XMLStorage

    if defense_db:          # read by the OmniClient the engine creates
        os.environ["OMNISCRAPE_DEFENSE_DB"] = defense_db
        os.environ["OMNISCRAPE_DEFENSE_STORE"] = "sqlite"
        os.environ["OMNISCRAPE_DEFENSE_MONITOR"] = "1"          # asked for on the command line: it beats a "0" set earlier
    parsed_host = urlsplit(url).hostname
    if not parsed_host:
        raise _fail(f"not a valid URL: {url}")
    host: str = parsed_host
    resume = resume or retry_failed
    keywords = [word.strip() for value in focus for word in value.split(",") if word.strip()]
    if focus and not keywords:
        raise click.UsageError("--focus needs a keyword")
    if stop_after_matches is not None and not keywords:
        raise click.UsageError("--stop-after-matches needs --focus")
    pool = build_pool(proxies_file, proxy_strategy)     # first: a bad proxy file must not cost an earlier output
    if proxy_data_limit is not None:
        if pool is None:
            raise click.UsageError("--proxy-data-limit needs proxies (--proxies FILE)")
        pool.max_bytes = proxy_data_limit
    out_path = Path(output)
    suffix = out_path.suffix.lower()
    backends: dict[str, type[BaseStorage]] = {".jsonl": JSONLStorage, ".ndjson": JSONLStorage, ".csv": CSVStorage,
                                              ".xml": XMLStorage, ".duckdb": DuckDBStorage}
    if suffix not in backends:
        hint = " (items are written one JSON object per line; use .jsonl)" if suffix == ".json" else ""
        raise _fail(f"output must end in .jsonl, .ndjson, .csv, .xml or .duckdb{hint}")
    cache = None
    if cache_file:
        from omniscrape.crawler.cache import CrawlCache

        cache = CrawlCache(cache_file, cache_mode)
    elif cache_mode != "revalidate":
        raise _fail("--cache-mode needs --cache FILE")
    # A fresh crawl replaces the previous output; --resume continues it and --append adds to it.
    if out_path.exists() and not (resume or append):
        out_path.unlink()
        console.print(f"[dim]replacing existing {output} (use --append to keep it)[/dim]")
    storage: BaseStorage = backends[suffix](output)  # type: ignore[call-arg]

    links = LinkExtractor(allow=[allow] if allow else None, deny=[deny] if deny else None, same_domain=True)

    class CliSpider(Spider):
        name = f"cli-{host}"
        start_urls = [url]
        allowed_domains = [host]

        async def parse(self, response, selector):
            page = build_scrape_result(response)
            item: dict[str, Any] = {"url": response.url, "status": response.status_code, "title": page.title,
                                    "content_type": page.content_type, "markdown": page.fit_markdown}
            entities = page.entities.model_dump(mode="json", exclude_defaults=True)
            if entities:
                item["entities"] = entities
            if page.product:
                item["product"] = page.product.model_dump(mode="json", exclude={"scraped_at"})
            if page.article:
                item["article"] = page.article.model_dump(mode="json")
            if markdown_dir:
                from omniscrape.crawler.templates import save_markdown

                item["file"] = save_markdown(markdown_dir, response.url, page.title, page.markdown)
            yield item
            for link in links.extract(selector, response.url):
                yield Request(link)

    # with proxies the engine gets a client of ours, which it does not close; the request limit belongs to that client
    client = None
    if pool is not None:
        client = OmniClient(proxy_pool=pool, retry_delay=0.1, requests_per_minute=requests_per_minute)
    engine = CrawlEngine(CliSpider(), storage=storage, use_checkpoint=resume, max_pages=max_pages,
                         max_depth=max_depth, concurrency=concurrency, download_delay=delay,
                         obey_robots=not no_robots, start_from_sitemap=sitemap, resume=resume, tier=tier,
                         requests_per_minute=None if client else requests_per_minute, block_pause_s=block_pause,
                         max_browser_pages=max_browser_pages, retry_failed=retry_failed, client=client,
                         focus=keywords or None, stop_after_matches=stop_after_matches, cache=cache)

    async def _go():
        with console.status(f"[bold green]Crawling {url} (max {max_pages} pages)..."):
            try:
                return await engine.run()
            finally:
                if cache is not None:
                    cache.close()
                if client is not None:
                    await client.close()

    stats = _run(_go())
    if stats.already_finished:
        console.print(f"[yellow]This crawl is already finished ({engine.queue_path}). Use --retry-failed to fetch the failed "
                      "pages again, or delete that file to start over.[/yellow]")
    summary = stats.to_dict()
    table = Table(title=f"Crawl finished -> {output}")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="magenta")
    for key, value in summary.items():
        table.add_row(str(key), str(value))
    if pool is not None:
        table.add_row("proxy_bytes", f"{pool.bytes_used:,}")
    console.print(table)
    if stats.data_limit_reached:
        kept = ("Run the same command again to continue." if resume
                else "The remaining pages are not saved: use --resume to be able to continue.")
        console.print(f"[yellow]Stopped at the proxy data limit. {kept}[/yellow]")


# ------------------------------------------------------------------------------------------ map
@cli.command("map")
@click.argument("url")
@click.option("--search", "-q", default=None, help="Rank URLs by relevance to these terms")
@click.option("--limit", type=int, default=200, show_default=True)
@click.option("--format", "-f", "fmt", type=click.Choice(["text", "json"]), default="text", show_default=True)
def map_(url: str, search: Optional[str], limit: int, fmt: str):
    """List a site's URLs from its sitemaps and start page (robots.txt respected)."""
    import omniscrape

    async def _go():
        with console.status(f"[bold green]Mapping {url}..."):
            return await omniscrape.map_site(url, search=search, limit=limit)

    urls = _run(_go())
    click.echo(json.dumps(urls, indent=2) if fmt == "json" else "\n".join(urls))
    console.print(f"[dim]{len(urls)} URLs[/dim]")


# --------------------------------------------------------------------------------------- extract
@cli.command()
@click.argument("url")
@click.option("--schema", "-s", "schema_path", default=None, type=click.Path(exists=True, dir_okay=False),
              help="JSON file: a schema of CSS/XPath selectors (see Selector.extract) or a generated schema "
                   "from `omniscrape schema generate`")
@click.option("--json-schema", "json_schema_path", default=None, type=click.Path(exists=True, dir_okay=False),
              help="JSON Schema file describing the data to fill using an LLM (needs --llm), or the target "
                   "model when applying a generated --schema")
@click.option("--llm", "llm_spec", default=None,
              help="LLM provider: claude, claude:MODEL or litellm:MODEL (default: $OMNISCRAPE_LLM_MODEL). "
                   "Page content is sent to this provider; keys come from the environment")
@click.option("--mode", type=click.Choice(["hybrid", "llm"]), default="hybrid", show_default=True,
              help="hybrid: only ask the model for fields the rule extractors could not find")
@click.option("--instructions", default=None, help="Extra instructions for the model")
@click.option("--max-input-tokens", type=int, default=16000, show_default=True,
              help="Estimated cap on the prompt size (page text is truncated to fit)")
@click.option("--max-output-tokens", type=int, default=None, help="Output token limit for the model")
@click.option("--max-cost", type=float, default=None, help="Stop before exceeding this many USD (needs a priced model)")
@click.option("--max-total-tokens", type=int, default=None, help="Stop before exceeding this many tokens")
@click.option("--cache/--no-cache", default=False, help="Cache results in ~/.omniscrape/llm_cache.db")
@click.option("--cache-path", default=None, type=click.Path(dir_okay=False), help="Use this SQLite file as the cache")
@click.option("--dry-run", is_flag=True, help="Show what would be sent and an estimate; make no model call")
@click.option("--no-heal", is_flag=True, help="Do not relocate moved elements when applying a generated schema")
@click.option("--output", "-o", default=None, type=click.Path(dir_okay=False), help="Write JSON to a file")
@_with_fetch_options
@proxy_options
def extract(url: str, schema_path: Optional[str], json_schema_path: Optional[str], llm_spec: Optional[str],
            mode: str, instructions: Optional[str], max_input_tokens: int, max_output_tokens: Optional[int],
            max_cost: Optional[float], max_total_tokens: Optional[int], cache: bool, cache_path: Optional[str],
            dry_run: bool, no_heal: bool, output: Optional[str], tier, stealth, proxy, header, timeout, wait_for,
            impersonate, http_version, engine, headed, state, proxies_file, proxy_strategy):
    """Extract fields from URL.

    With --schema FILE: CSS/XPath selectors (or a schema made by `omniscrape schema generate`, applied with no
    model). With --json-schema FILE and --llm: an LLM fills the schema (rules first, the model only for what is
    missing).
    """
    import omniscrape
    from omniscrape.cli import llm_cmd
    from omniscrape.exceptions import SchemaValidationError
    from omniscrape.parsers.selector import Selector

    if not schema_path and not json_schema_path:
        raise click.UsageError("give --schema FILE (selectors) and/or --json-schema FILE (LLM extraction)")
    try:
        schema = llm_cmd.load_json_file(schema_path) if schema_path else None
    except json.JSONDecodeError as exc:
        raise _fail(f"{schema_path} is not valid JSON: {exc}")
    generated = schema is not None and llm_cmd.is_generated_schema(schema)
    if schema_path and not generated and not isinstance(schema, dict):
        raise _fail("the schema file must contain a JSON object")
    if schema_path and not generated and json_schema_path:
        raise click.UsageError("--schema (CSS selectors) cannot be combined with --json-schema; "
                               "use one, or a generated schema with --json-schema")
    if llm_spec and not json_schema_path:
        raise click.UsageError("--llm needs --json-schema FILE")
    if json_schema_path and not generated and not dry_run:
        llm_cmd.require_llm_spec(llm_spec)           # a usage error before any network access

    model = llm_cmd.load_model(json_schema_path) if json_schema_path else None
    provider = None
    if model is not None and not generated and not dry_run:
        provider = llm_cmd.make_provider_or_exit(llm_spec, max_output_tokens)   # before any output

    pool = build_pool(proxies_file, proxy_strategy, proxy)
    opts = _fetch_options(tier, stealth, proxy, header, timeout, wait_for, impersonate, http_version, engine, headed, state)

    async def _go():
        with console.status(f"[bold green]Fetching {url}..."):
            if pool is not None:
                return await with_pool(pool, "fetch", url, opts)
            return await omniscrape.fetch(url, **opts)

    res = _run(_go())
    _print_advice(url, res.url, res.status_code, res.html, res.block_reason, state)

    if generated:
        from omniscrape.exceptions import ConfigError
        from omniscrape.llm.schema_gen import GeneratedSchema, extract_with

        assert schema_path is not None
        try:
            gen = GeneratedSchema.load(schema_path)
            if model is not None:
                data = extract_with(gen, res, model, url=res.url, heal=not no_heal).model_dump(
                    mode="json", by_alias=True)
            else:
                data, warnings = gen.apply(res, url=res.url, heal=not no_heal)
                for w in warnings:
                    console.print(f"[yellow]warning:[/yellow] {escape(w)}", highlight=False)
        except (ConfigError, SchemaValidationError) as exc:
            raise _fail(f"{type(exc).__name__}: {exc}")
        _emit(json.dumps(data, indent=2, ensure_ascii=False, default=str), output)
        return

    if model is not None:
        if dry_run:
            _emit(llm_cmd.estimate_json(res, model, spec=llm_spec, max_output_tokens=max_output_tokens, mode=mode,
                                        instructions=instructions, max_input_tokens=max_input_tokens), output)
            return
        _emit(llm_cmd.extract_llm_json(
            res, model, provider=provider, mode=mode, instructions=instructions, max_input_tokens=max_input_tokens,
            budget=llm_cmd.build_budget(max_cost, max_total_tokens), cache=llm_cmd.resolve_cache(cache, cache_path),
        ), output)
        return

    assert isinstance(schema, dict)
    try:
        data = Selector(res.html, url=res.url).extract(schema)
    except SchemaValidationError as exc:
        raise _fail(str(exc))
    _emit(json.dumps(data, indent=2, ensure_ascii=False, default=str), output)


# ------------------------------------------------------------------------------------------ schema
@cli.group("schema")
def schema_group():
    """Generate extraction schemas with an LLM (once), then extract without one."""


@schema_group.command("generate")
@click.argument("urls", nargs=-1, required=True)
@click.option("--json-schema", "json_schema_path", required=True, type=click.Path(exists=True, dir_okay=False),
              help="JSON Schema file describing the fields you want")
@click.option("--llm", "llm_spec", default=None,
              help="LLM provider: claude, claude:MODEL or litellm:MODEL (default: $OMNISCRAPE_LLM_MODEL). "
                   "A condensed copy of the sample pages is sent to this provider")
@click.option("--instructions", default=None, help="Extra instructions for the model")
@click.option("--min-coverage", type=float, default=1.0, show_default=True,
              help="Share of sample pages a required field must work on")
@click.option("--max-repairs", type=int, default=1, show_default=True, help="Repair rounds after the first answer")
@click.option("--max-input-tokens", type=int, default=24000, show_default=True,
              help="Estimated cap on the prompt size")
@click.option("--max-cost", type=float, default=None, help="Stop before exceeding this many USD (needs a priced model)")
@click.option("--max-total-tokens", type=int, default=None, help="Stop before exceeding this many tokens")
@click.option("--cache/--no-cache", default=False, help="Cache model answers in ~/.omniscrape/llm_cache.db")
@click.option("--cache-path", default=None, type=click.Path(dir_okay=False), help="Use this SQLite file as the cache")
@click.option("--dry-run", is_flag=True, help="Show an estimate of the prompt size; make no model call")
@click.option("--output", "-o", default=None, type=click.Path(dir_okay=False), help="Write the generated schema here")
@_with_fetch_options
def schema_generate(urls: tuple[str, ...], json_schema_path: str, llm_spec: Optional[str],
                    instructions: Optional[str], min_coverage: float, max_repairs: int, max_input_tokens: int,
                    max_cost: Optional[float], max_total_tokens: Optional[int], cache: bool,
                    cache_path: Optional[str], dry_run: bool, output: Optional[str], tier, stealth, proxy, header,
                    timeout, wait_for, impersonate, http_version, engine, headed, state):
    """Write selectors for a JSON Schema from 2+ sample pages (URLs), validated on all of them."""
    import omniscrape
    from omniscrape.cli import llm_cmd

    if len(urls) < 2:
        raise click.UsageError("give at least 2 sample page URLs so the selectors can be validated")
    model = llm_cmd.load_model(json_schema_path)
    provider = None
    if not dry_run:
        llm_cmd.require_llm_spec(llm_spec)
        provider = llm_cmd.make_provider_or_exit(llm_spec, None)
    opts = _fetch_options(tier, stealth, proxy, header, timeout, wait_for, impersonate, http_version, engine, headed, state)

    async def _go():
        with console.status(f"[bold green]Fetching {len(urls)} pages..."):
            return await omniscrape.fetch_many(list(urls), return_exceptions=True, **opts)

    fetched = _run(_go())
    failed = [(u, r) for u, r in zip(urls, fetched) if isinstance(r, Exception)]
    if failed:
        raise _fail("; ".join(f"{u}: {type(r).__name__}: {r}" for u, r in failed))
    if dry_run:
        _emit(llm_cmd.dry_run_generate(list(fetched), model, max_input_tokens), output)
        return
    _emit(llm_cmd.generate_json(
        list(fetched), model, provider=provider, instructions=instructions, max_input_tokens=max_input_tokens,
        min_coverage=min_coverage, max_repairs=max_repairs, budget=llm_cmd.build_budget(max_cost, max_total_tokens),
        cache=llm_cmd.resolve_cache(cache, cache_path),
    ), output)


# ---------------------------------------------------------------------------------------- session
@cli.command("session")
@click.argument("url")
@click.option("--save", "save_path", required=True, type=click.Path(dir_okay=False),
              help="Where to write the session file (cookies, localStorage, IndexedDB)")
@click.option("--engine", type=click.Choice(["auto", "patchright", "chromium"]), default="auto", show_default=True,
              help="Browser engine (auto: patchright if installed, else Playwright Chromium)")
@click.option("--channel", default=None, help="Use an installed browser, e.g. chrome or msedge")
def session_cmd(url: str, save_path: str, engine: str, channel: Optional[str]):
    """Open a real browser on URL so YOU can log in or set a location; save the session when you press Enter.

    Reuse it with --state FILE on get/extract, OmniClient(state=FILE), or DynamicFetcher/StealthFetcher(storage_state=FILE).
    Needs a display. OmniScrape does not solve or click CAPTCHAs and challenges: you do that part, in the window.
    """
    from omniscrape.fetchers.state import describe_state, load_storage_state
    from omniscrape.session import record_session

    console.print(f"[bold]Opening a browser on[/bold] {escape(url)}")
    saved = _run(record_session(url, save_path, engine=engine, channel=channel))
    console.print(f"[green]saved[/green] {escape(str(saved))} ({describe_state(load_storage_state(saved))})")
    console.print("[bold yellow]warning:[/bold yellow] this file holds your login cookies. Do not commit it, share it or "
                  "upload it; delete it when you are done. Sessions expire, so record a new one when requests start failing.")
    if os.name == "nt":
        console.print("[dim]On Windows the file keeps the access rights of its folder: keep it in a folder only you can read.[/dim]")


# ------------------------------------------------------------------------------------------ shell
@cli.command()
@click.argument("url", required=False)
@click.option("--plain", is_flag=True, help="Use the standard Python REPL even if IPython is installed")
def shell(url: Optional[str], plain: bool):
    """Interactive shell with omniscrape preloaded; pass URL to start with `page` fetched."""
    import omniscrape
    from omniscrape.curl import fetch_curl, parse_curl
    from omniscrape.parsers.selector import Selector

    namespace: dict[str, Any] = {
        "omniscrape": omniscrape, "Selector": Selector, "scrape_sync": omniscrape.scrape_sync,
        "fetch_sync": lambda u, **kw: asyncio.run(omniscrape.fetch(u, **kw)),
        "uncurl": parse_curl,
        "curl": lambda command, **kw: asyncio.run(fetch_curl(command, **kw)),
        "entities": omniscrape.extract_entities,
    }
    banner = ["OmniScrape shell", "  fetch_sync(url)   -> FetchResult", "  scrape_sync(url)  -> ScrapeResult",
              "  Selector(html)    -> parse and query with .css() / .xpath() / .find_all()",
              "  curl('curl ...')  -> FetchResult from a pasted 'Copy as cURL' command (uncurl() just parses it)",
              "  entities(html, url) -> recipes, events, jobs, reviews, FAQ, contacts, breadcrumbs, next page"]
    if url:
        try:
            namespace["response"] = namespace["fetch_sync"](url)
        except Exception as exc:
            raise _fail(f"{type(exc).__name__}: {exc}")
        namespace["page"] = Selector(namespace["response"].html, url=namespace["response"].url)
        banner.append(f"  response, page    -> {url} (HTTP {namespace['response'].status_code})")
    text = "\n".join(banner)

    if not plain:
        try:
            from IPython import start_ipython
        except ImportError:
            console.print("[dim]IPython not installed (pip install 'omni-scraper[shell]'); using the standard REPL[/dim]")
        else:
            click.echo(text)
            start_ipython(argv=["--no-banner"], user_ns=namespace)
            return
    import code

    code.interact(banner=text, local=namespace)


# -------------------------------------------------------------------------------------------- mcp
@cli.command()
@click.option("--transport", type=click.Choice(["stdio", "http"]), default="stdio", show_default=True,
              help="stdio for desktop agents; http serves streamable HTTP at /mcp")
@click.option("--host", default="127.0.0.1", show_default=True, help="Host for --transport http")
@click.option("--port", "-p", default=8000, show_default=True, help="Port for --transport http")
def mcp(transport: str, host: str, port: int):
    """Start the Model Context Protocol (MCP) server for AI agents."""
    from omniscrape.mcp.server import run_mcp_server

    run_mcp_server(transport=transport, host=host, port=port)


cli.add_command(proxies)
cli.add_command(serve)


def main() -> None:  # pragma: no cover - console-script helper
    cli(prog_name="omniscrape")


if __name__ == "__main__":
    sys.exit(cli())
