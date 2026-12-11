"""OmniScrape command line interface.

    omniscrape get URL [-f summary|json|markdown] [--css SELECTOR] [--tier N] [--stealth] ...
    omniscrape crawl URL --max-pages 100 -o items.jsonl [--resume]
    omniscrape map URL [--search TERMS]
    omniscrape extract URL --schema schema.json
    omniscrape extract URL --json-schema schema.json --llm claude [--dry-run]
    omniscrape schema generate URL URL --json-schema schema.json --llm claude -o generated.json
    omniscrape shell [URL]
    omniscrape mcp [--transport stdio|http]
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from omniscrape._version import __version__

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
                   http_version: Optional[str] = None) -> dict[str, Any]:
    opts: dict[str, Any] = {"tier": tier, "allow_stealth": stealth, "proxy": proxy,
                            "headers": _parse_headers(header) or None, "timeout": timeout}
    if wait_for:
        opts["wait_for"] = wait_for
    if impersonate:
        opts["impersonate"] = impersonate
    if http_version:
        opts["http_version"] = http_version
    return opts


def _fail(message: str) -> "click.exceptions.Exit":
    console.print(f"[bold red]error:[/bold red] {message}")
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
    click.option("--stealth", is_flag=True, help="Allow escalation to the stealth browser tier"),
    click.option("--proxy", default=None, help="Proxy URL, e.g. http://user:pass@host:8080"),
    click.option("--header", "-H", multiple=True, help=_HEADER_HELP),
    click.option("--timeout", type=float, default=30.0, show_default=True, help="Request timeout in seconds"),
    click.option("--wait-for", default=None, help="CSS selector to wait for (browser tiers)"),
    click.option("--impersonate", default=None,
                 help="Browser profile for the HTTP tier: chrome, edge, safari, firefox, chrome_android, safari_ios"),
    click.option("--http-version", type=click.Choice(["1.1", "2", "3"]), default=None,
                 help="HTTP version for the HTTP tier (3 = HTTP/3)"),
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
_FORMATS = ["summary", "json", "markdown", "html", "text"]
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
def get(url: str, fmt: Optional[str], css: Optional[str], output: Optional[str], tier, stealth, proxy, header,
        timeout, wait_for, impersonate, http_version):
    """Scrape and extract data from a single URL."""
    import omniscrape

    opts = _fetch_options(tier, stealth, proxy, header, timeout, wait_for, impersonate, http_version)

    async def _go():
        with console.status(f"[bold green]Scraping {url}..."):
            return await omniscrape.scrape(url, **opts)

    _output_result(_run(_go()), _resolve_format(fmt, output), output, css)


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
@cli.command()
@click.argument("url")
@click.option("--max-pages", type=int, default=50, show_default=True, help="Stop after this many pages")
@click.option("--depth", "max_depth", type=int, default=None, help="Maximum link depth from the start URL")
@click.option("--concurrency", "-c", type=int, default=5, show_default=True)
@click.option("--delay", type=float, default=0.0, show_default=True, help="Seconds between requests per domain")
@click.option("--output", "-o", default="omniscrape-items.jsonl", show_default=True,
              type=click.Path(dir_okay=False), help="Output file: .jsonl or .duckdb")
@click.option("--allow", default=None, help="Only follow URLs matching this regex")
@click.option("--deny", default=None, help="Never follow URLs matching this regex")
@click.option("--resume/--no-resume", default=False,
              help="Persist the queue and resume an interrupted crawl (appends to --output)")
@click.option("--append", is_flag=True, help="Append to an existing --output instead of replacing it")
@click.option("--no-robots", is_flag=True, help="Do not obey robots.txt (only for sites you own or may crawl)")
@click.option("--sitemap", is_flag=True, help="Also seed the queue from the site's sitemaps")
@click.option("--tier", "-t", type=int, default=1, show_default=True, help="Fetcher tier for every page")
def crawl(url: str, max_pages: int, max_depth: Optional[int], concurrency: int, delay: float, output: str,
          allow: Optional[str], deny: Optional[str], resume: bool, append: bool, no_robots: bool, sitemap: bool,
          tier: int):
    """Crawl a site from URL, extracting each page, and save items to a file."""
    from urllib.parse import urlsplit

    from omniscrape.client import build_scrape_result
    from omniscrape.crawler import CrawlEngine, LinkExtractor, Request, Spider
    from omniscrape.storage import BaseStorage, DuckDBStorage, JSONLStorage

    parsed_host = urlsplit(url).hostname
    if not parsed_host:
        raise _fail(f"not a valid URL: {url}")
    host: str = parsed_host
    out_path = Path(output)
    suffix = out_path.suffix.lower()
    if suffix not in (".jsonl", ".ndjson", ".duckdb"):
        hint = " (items are written one JSON object per line; use .jsonl)" if suffix == ".json" else ""
        raise _fail(f"output must end in .jsonl, .ndjson or .duckdb{hint}")
    # A fresh crawl replaces the previous output; --resume continues it and --append adds to it.
    if out_path.exists() and not (resume or append):
        out_path.unlink()
        console.print(f"[dim]replacing existing {output} (use --append to keep it)[/dim]")
    storage: BaseStorage = DuckDBStorage(output) if suffix == ".duckdb" else JSONLStorage(output)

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
            yield item
            for link in links.extract(selector, response.url):
                yield Request(link)

    engine = CrawlEngine(CliSpider(), storage=storage, use_checkpoint=resume, max_pages=max_pages,
                         max_depth=max_depth, concurrency=concurrency, download_delay=delay,
                         obey_robots=not no_robots, start_from_sitemap=sitemap, resume=resume, tier=tier)

    async def _go():
        with console.status(f"[bold green]Crawling {url} (max {max_pages} pages)..."):
            return await engine.run()

    stats = _run(_go())
    summary = stats.to_dict()
    table = Table(title=f"Crawl finished -> {output}")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="magenta")
    for key, value in summary.items():
        table.add_row(str(key), str(value))
    console.print(table)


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
def extract(url: str, schema_path: Optional[str], json_schema_path: Optional[str], llm_spec: Optional[str],
            mode: str, instructions: Optional[str], max_input_tokens: int, max_output_tokens: Optional[int],
            max_cost: Optional[float], max_total_tokens: Optional[int], cache: bool, cache_path: Optional[str],
            dry_run: bool, no_heal: bool, output: Optional[str], tier, stealth, proxy, header, timeout, wait_for,
            impersonate, http_version):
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

    opts = _fetch_options(tier, stealth, proxy, header, timeout, wait_for, impersonate, http_version)
    opts.pop("allow_stealth")

    async def _go():
        with console.status(f"[bold green]Fetching {url}..."):
            return await omniscrape.fetch(url, allow_stealth=stealth, **opts)

    res = _run(_go())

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
                    timeout, wait_for, impersonate, http_version):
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
    opts = _fetch_options(tier, stealth, proxy, header, timeout, wait_for, impersonate, http_version)
    opts.pop("allow_stealth")

    async def _go():
        with console.status(f"[bold green]Fetching {len(urls)} pages..."):
            return await omniscrape.fetch_many(list(urls), allow_stealth=stealth, return_exceptions=True, **opts)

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


def main() -> None:  # pragma: no cover - console-script helper
    cli(prog_name="omniscrape")


if __name__ == "__main__":
    sys.exit(cli())
