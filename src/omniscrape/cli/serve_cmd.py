"""``omniscrape serve``: the read-only monitoring API.

The command line imports this module at start-up, so FastAPI, uvicorn and the monitoring code are only imported when the
command runs. Everything is written to stderr; stdout stays empty."""

from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape

from omniscrape.exceptions import ConfigError

console = Console(stderr=True)

INSTALL_HINT = "The monitoring API needs: pip install 'omni-scraper[api]'"
# uvicorn's default sends its access log to stdout and with query strings; ours is in omniscrape.api.security
LOG_CONFIG: dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(levelname)s: %(message)s"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "plain", "stream": "ext://sys.stderr"}},
    "loggers": {"uvicorn": {"handlers": ["stderr"], "level": "INFO", "propagate": False}},
}
# reasons that pass by themselves: the server starts and answers once the writer lets go
_TEMPORARY = ("SQLITE_BUSY", "SQLITE_LOCKED")
_PROBLEMS = {
    "NotADefenseDatabase": "it is a database of something else (no OmniScrape monitoring tables); it was not touched",
    "SchemaVersionError": "it was written by an incompatible version of OmniScrape; it was not touched",
    "SQLITE_NOTADB": "it is not a SQLite database; it was not touched",
    "SQLITE_CORRUPT": "it is corrupt; it was not touched",
    "SQLITE_CANTOPEN": "it cannot be opened: the file or its -wal / -shm files are not readable, or its folder is not "
                       "writable while another process is writing",
}


def _fail(message: str) -> "click.exceptions.Exit":
    console.print(f"[bold red]error:[/bold red] {escape(message)}", highlight=False, soft_wrap=True)
    return click.exceptions.Exit(1)


def _note(message: str) -> None:
    console.print(f"[yellow]{escape(message)}[/yellow]", highlight=False, soft_wrap=True)


def _check_database(store: Any) -> None:
    """Say at start-up what is wrong with the database (never its path: the caller knows which one they named)."""
    from omniscrape.api.readonly import StoreUnavailable

    if not store.exists():
        _note("the monitoring database does not exist yet: results appear once another process writes it")
        return
    try:
        store.check()
    except StoreUnavailable as exc:
        if exc.reason.startswith(_TEMPORARY):
            _note(f"the monitoring database is busy ({exc.reason}): requests answer once it can be read")
            return
        problem = _PROBLEMS.get(exc.reason, f"it cannot be read ({exc.reason})")
        raise _fail(f"the monitoring database cannot be used: {problem}")


@click.command()
@click.option("--host", default="127.0.0.1", show_default=True,
              help="Address to listen on; anything but loopback needs OMNISCRAPE_API_TOKEN")
@click.option("--port", "-p", type=click.IntRange(1, 65535), default=8765, show_default=True, help="Port to listen on")
@click.option("--db", default=None, type=click.Path(dir_okay=False),
              help="SQLite monitoring database to read, written by `crawl --db` or a client's monitor "
                   "(default: OMNISCRAPE_DEFENSE_DB)")
@click.option("--store", type=click.Choice(["memory", "sqlite"]), default=None,
              help="Store to serve (default: sqlite when a database is named, else memory)")
@click.option("--allow-host", "allow_host", multiple=True,
              help="Also accept this Host header: a reverse proxy's name, or this machine's address (repeatable)")
def serve(host: str, port: int, db: Optional[str], store: Optional[str], allow_host: tuple[str, ...]) -> None:
    """Serve the read-only monitoring API: GET /api/defense/status, /domains, /events and /diagnostics.

    With OMNISCRAPE_API_TOKEN set, every request needs 'Authorization: Bearer TOKEN'.
    """
    from omniscrape.api.security import is_loopback, token_from_env

    host = host.strip().strip("[]")
    if not host:
        raise click.UsageError("--host must not be empty")
    if db and store == "memory":
        raise click.UsageError("--db is a SQLite file: it cannot be used with --store memory")
    token = token_from_env()
    if not token and not is_loopback(host):
        raise _fail("a --host other than loopback needs OMNISCRAPE_API_TOKEN to be set; nothing was started")
    try:
        import uvicorn

        from omniscrape.api.app import ApiSettings, create_app, open_monitor
    except ImportError as exc:
        if (exc.name or "").split(".")[0] not in ("fastapi", "starlette", "uvicorn"):
            raise
        raise _fail(INSTALL_HINT)
    try:
        monitor = open_monitor(db=db, store=store)
        app = create_app(monitor, ApiSettings(token=token, host=host, allowed_hosts=allow_host))
    except ConfigError as exc:
        raise _fail(exc.message)
    if monitor.store.backend == "sqlite":
        _check_database(monitor.store)
    else:
        _note("the memory store is per process: this server will not see what other processes record (use --db FILE)")
    if not token:
        _note("no OMNISCRAPE_API_TOKEN is set: any program on this computer can read the results")
    if host in ("0.0.0.0", "::") and not allow_host:
        _note("only loopback Host headers are accepted: add --allow-host NAME_OR_ADDRESS for requests from other machines")
    try:
        # workers: an application object can have only one, and uvicorn would otherwise take WEB_CONCURRENCY
        uvicorn.run(app, host=host, port=port, workers=1, log_config=LOG_CONFIG, access_log=False, proxy_headers=False,
                    server_header=False, ws="none", lifespan="off")
    except KeyboardInterrupt:          # uvicorn has shut down and passes Ctrl+C on
        pass
