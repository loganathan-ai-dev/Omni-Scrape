"""``CrawlEngine.stream()``: a bounded buffer that makes the workers wait for a slow reader, without deadlocks."""

import asyncio
import sqlite3

import pytest

from omniscrape.crawler import CrawlEngine, Request, Spider
from omniscrape.crawler import engine as engine_module
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult

PAGES, PER_PAGE, CONCURRENCY = 30, 5, 3


class Client:
    def __init__(self):
        self.fetched = []

    async def fetch(self, url, **kwargs):
        await asyncio.sleep(0)
        self.fetched.append(int(url.rsplit("/", 1)[1]))
        return FetchResult(url=url, status_code=200, html="<p>x</p>")

    async def close(self):
        pass


class Many(Spider):
    name = "many"
    start_urls = [f"https://a.example/{i}" for i in range(PAGES)]
    concurrency = CONCURRENCY
    produced = 0

    async def parse(self, response, selector):
        page = int(response.url.rsplit("/", 1)[1])
        for k in range(PER_PAGE):
            self.produced += 1
            yield {"page": page, "k": k}


def engine(spider=None, client=None, **options):
    return CrawlEngine(spider or Many(), client=client or Client(), obey_robots=False, tier=1, **options)


async def settle():
    for _ in range(500):
        await asyncio.sleep(0)


def rows(path):
    conn = sqlite3.connect(path)
    try:
        return {int(url.rsplit("/", 1)[1]): state for url, state in conn.execute("SELECT url, state FROM requests")}
    finally:
        conn.close()


def running():
    return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]


async def test_a_slow_reader_makes_the_workers_wait():
    spider, client = Many(), Client()
    stream = engine(spider, client).stream(max_buffered=4)
    got = [await stream.__anext__()]
    await settle()                                              # everything that can run without the reader has run
    # read + buffered + one in the hands of each waiting worker; no further page was started
    assert spider.produced <= 1 + 4 + CONCURRENCY and len(client.fetched) <= CONCURRENCY + 2
    got += [item async for item in stream]
    assert len(got) == PAGES * PER_PAGE and len(client.fetched) == PAGES
    assert len({(i["page"], i["k"]) for i in got}) == PAGES * PER_PAGE


async def test_the_default_buffer_is_bounded():
    spider = Many()
    spider.start_urls = [f"https://a.example/{i}" for i in range(100)]
    stream = engine(spider).stream()
    await stream.__anext__()
    await settle()
    assert spider.produced <= 1 + 100 + CONCURRENCY
    await stream.aclose()


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, None])
async def test_the_buffer_size_is_checked(bad):
    with pytest.raises(ConfigError):
        await engine().stream(max_buffered=bad).__anext__()


async def test_stopping_early_neither_hangs_nor_marks_unread_pages_done(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "CANCEL_GRACE_S", 3600)          # aclose must not sit this out
    path = str(tmp_path / "q.db")
    stream = engine(queue_path=path).stream(max_buffered=2)
    got = [await stream.__anext__() for _ in range(12)]
    await settle()
    await asyncio.wait_for(stream.aclose(), 30)
    assert running() == []
    state = rows(path)
    done = {page for page, value in state.items() if value == "done"}
    waiting = {page for page, value in state.items() if value == "pending"}
    assert done | waiting == set(range(PAGES)) and len(done) <= (12 + 2) // PER_PAGE + 1
    again = Client()
    rest = [item async for item in engine(client=again, queue_path=path).stream(max_buffered=2)]
    assert set(again.fetched) == waiting
    assert {i["page"] for i in got + rest} == set(range(PAGES))


async def test_max_pages_ends_with_a_tiny_buffer():
    client = Client()
    got = []
    async for item in engine(client=client, max_pages=7).stream(max_buffered=1):
        await asyncio.sleep(0)
        got.append(item)
    await settle()
    assert len(client.fetched) == 7 and len(got) == 7 * PER_PAGE and running() == []


async def test_an_error_that_ends_the_crawl_reaches_the_reader(monkeypatch):
    monkeypatch.setattr(engine_module, "CANCEL_GRACE_S", 3600)

    class Broken:
        async def write(self, item):
            if item["page"] > 3:
                raise OSError("disk full")

        async def close(self):
            pass

    got = []

    async def read():
        async for item in CrawlEngine(Many(), Broken(), client=Client(), obey_robots=False, tier=1).stream(max_buffered=1):
            await asyncio.sleep(0.001)
            got.append(item)

    with pytest.raises(OSError, match="disk full"):
        await asyncio.wait_for(read(), 30)
    await settle()
    assert got and running() == []


async def test_a_failing_callback_does_not_stop_the_stream():
    class Fails(Many):
        async def parse(self, response, selector):
            yield {"url": response.url}
            raise RuntimeError("boom")

    stats_engine = engine(Fails())
    got = [item async for item in stats_engine.stream(max_buffered=1)]
    assert len(got) == PAGES and stats_engine.stats.failed == PAGES


async def test_a_failure_before_the_start_is_raised():
    class Typo(Many):
        default_session = "nope"

    with pytest.raises(ConfigError):
        await asyncio.wait_for(engine(Typo()).stream(max_buffered=1).__anext__(), 30)


async def test_cancelling_the_reader_cancels_the_crawl(monkeypatch):
    monkeypatch.setattr(engine_module, "CANCEL_GRACE_S", 3600)
    reading = asyncio.Event()

    async def read():
        async for _ in engine().stream(max_buffered=1):
            reading.set()
            await asyncio.sleep(3600)

    task = asyncio.create_task(read())
    await reading.wait()
    await settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(50):
        if not running():
            break
        await asyncio.sleep(0.01)                               # the abandoned generator is closed by the event loop
    assert running() == []


def test_a_break_without_aclose_does_not_hang_the_program(monkeypatch):
    monkeypatch.setattr(engine_module, "CANCEL_GRACE_S", 3600)

    async def main():
        async for item in engine().stream(max_buffered=1):
            return item

    assert asyncio.run(asyncio.wait_for(main(), 30)) is not None


async def test_run_without_a_stream_does_not_wait_for_anyone():
    stats = await engine().run()
    assert stats.items == PAGES * PER_PAGE


async def test_requests_and_items_mixed_with_a_full_buffer(tmp_path):
    class Chain(Spider):
        name = "chain"
        start_urls = ["https://a.example/0"]
        concurrency = 2

        async def parse(self, response, selector):
            page = int(response.url.rsplit("/", 1)[1])
            yield {"page": page}
            if page < 20:
                yield Request(f"https://a.example/{page + 1}")
                yield {"page": page}

    got = [item async for item in engine(Chain(), queue_path=str(tmp_path / "q.db")).stream(max_buffered=1)]
    assert len(got) == 41


class Store:
    def __init__(self):
        self.saved = []

    async def write(self, item):
        self.saved.append((item["page"], item["k"]))

    async def close(self):
        pass


@pytest.mark.parametrize("max_buffered", [4, 100])
async def test_leaving_early_and_resuming_stores_nothing_twice(tmp_path, max_buffered):
    store, path = Store(), str(tmp_path / "q.db")
    stream = engine(storage=store, queue_path=path).stream(max_buffered=max_buffered)
    async for _ in stream:
        if len(store.saved) >= 12:
            break
    await stream.aclose()
    assert not running()
    await engine(storage=store, queue_path=path).run()
    assert len(store.saved) == len(set(store.saved)) == PAGES * PER_PAGE
