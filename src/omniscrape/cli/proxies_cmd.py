"""``omniscrape proxies check FILE`` and the ``--proxies`` / ``--proxy-strategy`` options of other commands.

Nothing here prints a proxy password; the one place passwords are written is the ``--output`` file, which is created
readable by its owner only (where the system supports that).

The command line imports this module at start-up, so the fetch code (curl_cffi, Playwright) is only imported when used.
"""

import asyncio
import os
import statistics
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, Sequence

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from omniscrape.exceptions import ConfigError, ConnectionTimeoutError, DNSResolutionError, SSLHandshakeError

if TYPE_CHECKING:
    from omniscrape.fetchers.pool import ProxyPoolManager
    from omniscrape.fetchers.proxy import ProxyURL

STRATEGIES = ("round_robin", "random", "sticky", "latency")        # as fetchers.pool.STRATEGIES (a test compares them)
ENV_FILE = "OMNISCRAPE_PROXIES_FILE"
DEFAULT_URL = "https://example.com/"
_PROXY_FAULTS = {407: "407 (credentials refused)", 502: "502 from the proxy or gateway", 504: "504 gateway timeout"}
_SHOWN_DEAD = 20

console = Console(stderr=True)


# ------------------------------------------------------------------------------------------ options for other commands
def proxy_options(fn: Any) -> Any:
    """Add ``--proxies FILE`` and ``--proxy-strategy`` to a command."""
    fn = click.option("--proxy-strategy", type=click.Choice(list(STRATEGIES)), default="round_robin", show_default=True,
                      help="How --proxies picks a proxy")(fn)
    return click.option("--proxies", "proxies_file", default=None, type=click.Path(dir_okay=False),
                        help=f"Text file of proxies, one per line (default: the {ENV_FILE} variable)")(fn)


def build_pool(proxies_file: Optional[str], strategy: str = "round_robin",
               proxy: Optional[str] = None) -> Optional["ProxyPoolManager"]:
    """The pool a command should use, or ``None``. ``--proxy`` with ``--proxies`` is a usage error; ``--proxy`` alone
    wins over the environment variable. A bad file is reported (without its content) and ends the command."""
    if proxies_file and proxy:
        raise click.UsageError("use --proxy or --proxies, not both")
    path = proxies_file or (None if proxy else os.environ.get(ENV_FILE))
    if not path:
        return None
    from omniscrape.fetchers.pool import ProxyPoolManager

    try:
        return ProxyPoolManager.from_file(path, strategy=strategy)
    except ConfigError as exc:
        console.print(f"[bold red]error:[/bold red] {escape(str(exc))}")
        raise click.exceptions.Exit(1)


async def with_pool(pool: "ProxyPoolManager", method: str, url: str, options: dict[str, Any]) -> Any:
    """``omniscrape.fetch`` / ``omniscrape.scrape`` (``method``) through ``pool``, with the options the command line builds
    for those functions."""
    from omniscrape.client import OmniClient

    call = {k: v for k, v in options.items() if k != "proxy"}
    client_options = {k: call.pop(k) for k in ("timeout", "state", "fetcher_options") if k in call}
    async with OmniClient(proxy_pool=pool, **client_options) as client:
        return await getattr(client, method)(url, **call)


# ------------------------------------------------------------------------------------------ check
@dataclass
class ProxyCheck:
    proxy: "ProxyURL"
    line: str                       # as written in the file (kept for --output; holds the password)
    status: int = 0                 # the HTTP status seen, 0 when no response arrived
    latency_ms: float = 0.0
    error: str = ""                 # empty when the proxy works

    @property
    def ok(self) -> bool:
        return not self.error


def _reason(exc: BaseException) -> str:
    """A short class of failure. Only fixed texts: an error message is not repeated."""
    low = str(exc).lower()
    if isinstance(exc, ConnectionTimeoutError):
        return "timeout"
    if "response 407" in low:
        return _PROXY_FAULTS[407]
    if isinstance(exc, DNSResolutionError):
        return "name not resolved"
    if isinstance(exc, SSLHandshakeError):
        return "TLS failure"
    if "connect to" in low or "refused" in low:
        return "cannot connect"
    if "empty reply" in low or "reset" in low or "closed" in low:
        return "connection dropped"
    return type(exc).__name__


async def check_proxies(entries: Sequence[tuple[str, str]], url: str = DEFAULT_URL, *, concurrency: int = 50,
                        timeout: float = 15.0) -> list[ProxyCheck]:
    """One GET of ``url`` through every ``(line, proxy)``; results in the given order. A proxy works when the request
    gets an answer other than 407, 502 or 504 (a 403 or 429 is the site's answer: the proxy delivered it)."""
    from omniscrape.fetchers.http import FastFetcher
    from omniscrape.fetchers.proxy import parse_proxy

    checks = [ProxyCheck(parse_proxy(proxy), line) for line, proxy in entries]
    fetcher = FastFetcher(max_connections=concurrency, stateless=True)
    limit = asyncio.Semaphore(concurrency)

    async def one(check: ProxyCheck) -> None:
        async with limit:
            try:
                result = await fetcher.fetch(url, proxy=check.proxy, timeout=timeout)
            except Exception as exc:
                check.error = _reason(exc)
                return
            check.status, check.latency_ms = result.status_code, result.latency_ms
            check.error = _PROXY_FAULTS.get(result.status_code, "")

    try:
        await asyncio.gather(*(one(c) for c in checks))
    finally:
        await fetcher.close()
    return checks


def write_proxy_list(path: str, lines: Sequence[str]) -> None:
    """Write proxy lines (passwords included) to ``path``, readable and writable by the owner only on POSIX. On Windows
    the file takes the permissions of its folder."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        try:
            os.chmod(path, 0o600)      # the mode above is ignored for a file that already existed: tighten before writing
        except OSError:  # pragma: no cover - a file system without permissions
            pass
        handle.writelines(f"{line}\n" for line in lines)


def _summary(checks: list[ProxyCheck]) -> None:
    working = [c for c in checks if c.ok]
    table = Table(title="Proxy check")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="magenta")
    table.add_row("Checked", str(len(checks)))
    table.add_row("Working", str(len(working)))
    table.add_row("Dead", str(len(checks) - len(working)))
    if working:
        times = sorted(c.latency_ms for c in working)
        p90 = times[min(len(times) - 1, int(len(times) * 0.9))]
        table.add_row("Latency min / median / p90 / max",
                      f"{times[0]:.0f} / {statistics.median(times):.0f} / {p90:.0f} / {times[-1]:.0f} ms")
        other = Counter(c.status for c in working if c.status >= 400)
        for status, count in sorted(other.items()):
            table.add_row(f"  working, site answered {status}", str(count))
    for reason, count in Counter(c.error for c in checks if not c.ok).most_common():
        table.add_row(f"  dead: {reason}", str(count))
    console.print(table)
    dead = [c for c in checks if not c.ok]
    for check in dead[:_SHOWN_DEAD]:
        console.print(f"[dim]dead[/dim] {escape(check.proxy.masked)}  {escape(check.error)}", highlight=False)
    if len(dead) > _SHOWN_DEAD:
        console.print(f"[dim]... and {len(dead) - _SHOWN_DEAD} more[/dim]")


@click.group("proxies")
def proxies() -> None:
    """Work with proxy list files (one proxy per line: host:port:user:pass, user:pass@host:port, host:port or a URL)."""


@proxies.command("check")
@click.argument("file", type=click.Path(dir_okay=False))
@click.option("--url", default=DEFAULT_URL, show_default=True, help="Page to request through every proxy")
@click.option("--concurrency", "-c", type=click.IntRange(min=1, max=500), default=50, show_default=True)
@click.option("--timeout", type=click.FloatRange(min=0, min_open=True), default=15.0, show_default=True,
              help="Seconds per proxy")
@click.option("--limit", type=click.IntRange(min=1), default=None, help="Check only the first N proxies")
@click.option("--output", "-o", default=None, type=click.Path(dir_okay=False),
              help="Write the working proxies to this file (it will hold their passwords)")
def check(file: str, url: str, concurrency: int, timeout: float, limit: Optional[int], output: Optional[str]) -> None:
    """Request URL through every proxy of FILE and report which work. Exit code 1 when none does."""
    from omniscrape.fetchers.pool import read_proxy_file

    if output and os.path.exists(output) and os.path.exists(file) and os.path.samefile(output, file):
        raise click.UsageError("--output must not be the input file")
    try:
        entries = read_proxy_file(file)
    except ConfigError as exc:
        console.print(f"[bold red]error:[/bold red] {escape(str(exc))}")
        raise click.exceptions.Exit(1)
    if not entries:
        console.print(f"[bold red]error:[/bold red] no proxies in {escape(file)}")
        raise click.exceptions.Exit(1)
    selected = [(line, proxy) for _, line, proxy in entries[:limit]]
    try:
        with console.status(f"Checking {len(selected)} proxies..."):
            checks = asyncio.run(check_proxies(selected, url, concurrency=concurrency, timeout=timeout))
    except KeyboardInterrupt:
        raise click.exceptions.Exit(130)
    _summary(checks)
    working = [c.line for c in checks if c.ok]
    if output:
        try:
            write_proxy_list(output, working)
        except OSError as exc:
            console.print(f"[bold red]error:[/bold red] cannot write {escape(output)}: {escape(exc.strerror or '')}")
            raise click.exceptions.Exit(1)
        console.print(f"[green]wrote[/green] {len(working)} working proxies to {escape(output)}")
        console.print("[bold yellow]warning:[/bold yellow] this file holds proxy passwords. Keep it private and out of "
                      "version control.")
    if not working:
        raise click.exceptions.Exit(1)
