"""Drive every proxy error path and search everything that comes out (logs, warnings, exceptions with their whole
chain, reprs, dumps, dead letters) for the password. The credentials are made up."""

import asyncio
import logging
import traceback
import warnings

import pytest

from omniscrape.client import OmniClient, build_scrape_result
from omniscrape.exceptions import NetworkError
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.fetchers.pool import ProxyPoolManager
from omniscrape.fetchers.registry import create_fetcher
from omniscrape.resilience.dead_letter import DeadLetterQueue
from tests.unit.proxy_helpers import SITE, USER, Origin, Proxy, closed_port_line, spellings

# the encoded and base64 forms of user:password, and the fragments a half-quoted message would still show
NEEDLES = [*spellings(), "Zk9#pw", "q/7@x"]


class Recorder(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.text: list[str] = []

    def emit(self, record):
        self.text.append(record.getMessage())
        if record.exc_info:
            self.text.append("".join(traceback.format_exception(*record.exc_info)))


@pytest.fixture
def seen():
    """Everything to be searched: the test adds to it, every log record and warning lands in it too."""
    recorder = Recorder()
    loggers = [logging.getLogger(n) for n in ["", *logging.root.manager.loggerDict] if n == "" or n.startswith("omniscrape")]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.addHandler(recorder)
        logger.setLevel(logging.DEBUG)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield recorder.text
        recorder.text.extend(str(w.message) for w in caught)
    for logger, level in zip(loggers, levels):
        logger.removeHandler(recorder)
        logger.setLevel(level)


def everything_about(exc: BaseException) -> list[str]:
    """The traceback plus, for every exception in the chain, its texts and attributes."""
    out = ["".join(traceback.format_exception(exc))]
    pending, visited = [exc], set()
    while pending:
        item = pending.pop()
        if item is None or id(item) in visited:
            continue
        visited.add(id(item))
        out += [str(item), repr(item), repr(item.args), repr(getattr(item, "__dict__", {}))]
        pending += [item.__cause__, item.__context__]
    return out


def assert_clean(texts):
    blob = "\n".join(texts)
    for needle in NEEDLES:
        at = blob.find(needle)
        assert at < 0, f"leaked {needle!r}: ...{blob[max(0, at - 200):at + 60]}..."


@pytest.fixture(scope="module")
def origin():
    server = Origin()
    yield server
    server.close()


@pytest.fixture
def local(origin):
    made = {"good": Proxy(origin.port), "deny": Proxy(origin.port, mode="deny"), "slow": Proxy(origin.port, delay=3.0),
            "drop": Proxy(origin.port, mode="drop")}
    yield made
    for proxy in made.values():
        proxy.close()


class Quoting(BaseFetcher):
    """A third-party fetcher that puts the proxy it was given, and the password alone, into its errors."""

    def __init__(self, error=NetworkError):
        self.error = error

    async def fetch(self, url, *, proxy=None, **kwargs):
        try:
            raise OSError(f"raw socket failure via {proxy} password {proxy.password}")
        except OSError as inner:
            raise self.error(f"could not use {proxy} ({proxy.password})") from inner

    async def close(self):
        pass


async def test_no_error_path_shows_the_password(local, seen, tmp_path, capfd):
    lines = {name: proxy.line for name, proxy in local.items()}
    lines["dead"] = closed_port_line()
    lines["dns"] = f"no-such-proxy.invalid:8080:{USER}:{local['good'].password}"
    dead_letters = DeadLetterQueue(db_path=str(tmp_path / "dead.db"))
    results = []

    async def attempt(client, url, **kwargs):
        try:
            result = await client.fetch(url, **kwargs)
        except Exception as exc:
            seen.extend(everything_about(exc))
        else:
            results.append(result)

    for name, line in lines.items():
        for url in (f"{SITE}/", "https://site.test/"):             # plain forwarding and CONNECT
            pool = ProxyPoolManager([line])
            async with OmniClient(proxy_pool=pool, retries=1, retry_delay=0.01, timeout=1.0,
                                  dead_letter=dead_letters) as client:
                await attempt(client, url, tier=1)
                seen.extend([repr(pool), repr(pool.proxies), str(pool.stats()), repr(client), repr(vars(client)),
                             repr(client.proxy_pool), pool.proxy_id(line)])
            async with OmniClient(proxy=line, retries=0, timeout=1.0, dead_letter=dead_letters) as client:
                await attempt(client, url, tier=1)
                seen.extend([repr(client.proxy), repr(vars(client))])
    # an HTTP-style fetcher of another library
    async with OmniClient(retries=0, dead_letter=dead_letters, timeout=1.0) as client:
        pytest.importorskip("httpx")
        for line in (lines["deny"], lines["dead"]):
            await attempt(client, "https://site.test/", tier="httpx", proxy=line)
    # a custom fetcher that quotes the proxy, through the retries and the dead-letter queue
    for error in (NetworkError, RuntimeError):
        async with OmniClient(proxy_pool=ProxyPoolManager([lines["good"]]), retries=1, retry_delay=0.01,
                              dead_letter=dead_letters) as client:
            client._fetchers["http"] = Quoting(error)
            await attempt(client, f"{SITE}/", tier=1)
    # the fetcher used directly
    fetcher = create_fetcher("http")
    for name in ("dead", "deny"):
        try:
            await fetcher.fetch("https://site.test/", proxy=lines[name], timeout=2)
        except Exception as exc:
            seen.extend(everything_about(exc))
    await fetcher.close()

    assert any(r.status_code == 407 for r in results) and any(r.status_code == 200 for r in results)
    for result in results:
        scraped = build_scrape_result(result)
        seen.extend([repr(result), result.model_dump_json(), str(result.model_dump()), repr(scraped),
                     scraped.model_dump_json(), repr(result._proxy)])
    rows = dead_letters.list(1000)
    assert len(rows) > 10
    seen.extend(str(row) for row in rows)
    await asyncio.sleep(0)
    seen.extend(capfd.readouterr())
    assert any("Retry attempt" in text for text in seen)          # the logs really are being captured
    assert any("(user t***)" in text for text in seen)
    assert_clean(seen)


def test_parse_errors_show_nothing(seen, tmp_path):
    password = spellings()[0]
    for text in (f"203.0.113.5:99999:{USER}:{password}", f"{USER}:{password}@nowhere", f"ftp://{USER}:{password}@h.test:1",
                 f"{password}", f"http://{USER}:{password}@[::1:80"):
        for make in (lambda: OmniClient(proxy=text), lambda: ProxyPoolManager([text])):
            try:
                make()
            except Exception as exc:
                seen.extend([str(exc), repr(exc), repr(exc.__context__), repr(exc.__cause__)])
            else:
                pytest.fail("accepted a bad proxy")
    path = tmp_path / "list.txt"
    path.write_text(f"{USER}:{password}@nowhere\n", encoding="utf-8")
    try:
        ProxyPoolManager.from_file(path)
    except Exception as exc:
        seen.extend([str(exc), repr(exc)])
    assert_clean(seen)
