"""The saved queue writes one transaction per page (its new links plus its done mark) and survives a killed process."""

import asyncio
import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import omniscrape
from omniscrape.crawler import CrawlEngine, Request, RequestQueue, Spider
from omniscrape.crawler import queue as queue_module
from omniscrape.models import FetchResult

PAGES, FAN, CONCURRENCY = 60, 3, 4


class Client:
    def __init__(self, on_fetch=None):
        self.fetched, self.on_fetch = [], on_fetch

    async def fetch(self, url, **kwargs):
        await asyncio.sleep(0)
        self.fetched.append(url)
        if self.on_fetch is not None:
            await self.on_fetch(len(self.fetched))
        return FetchResult(url=url, status_code=200, html="<p>page</p>")

    async def close(self):
        pass


class Tree(Spider):
    name = "tree"
    start_urls = ["https://a.example/0"]
    concurrency = CONCURRENCY

    async def parse(self, response, selector):
        i = int(response.url.rsplit("/", 1)[1])
        for k in range(FAN * i + 1, FAN * i + FAN + 1):
            if k < PAGES:
                yield Request(f"https://a.example/{k}")
        yield Request("https://a.example/0")                          # a duplicate on every page


def rows(path):
    conn = sqlite3.connect(path)
    try:
        return {int(url.rsplit("/", 1)[1]): state for url, state in conn.execute("SELECT url, state FROM requests")}
    finally:
        conn.close()


@pytest.fixture
def statements(monkeypatch):
    seen = []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(lambda sql: seen.append(sql.split()[0].upper()))
        return conn

    monkeypatch.setattr(queue_module.sqlite3, "connect", traced)
    return seen


async def test_one_transaction_per_page(tmp_path, statements):
    await CrawlEngine(Tree(), client=Client(), obey_robots=False, tier=1, queue_path=str(tmp_path / "q.db")).run()
    begins, commits = statements.count("BEGIN"), statements.count("COMMIT")
    writes = sum(statements.count(word) for word in ("INSERT", "UPDATE", "DELETE"))
    assert begins == commits and writes >= 2 * PAGES
    assert PAGES <= commits <= PAGES + 5              # one per page, plus reset, the start URL and the two seeding marks


async def test_nothing_is_written_outside_a_transaction(tmp_path, statements):
    await CrawlEngine(Tree(), client=Client(), obey_robots=False, tier=1, queue_path=str(tmp_path / "q.db")).run()
    inside = False
    for word in statements:
        if word in ("BEGIN", "COMMIT"):
            inside = word == "BEGIN"
        elif word in ("INSERT", "UPDATE", "DELETE"):
            assert inside, "an autocommitted write"


async def test_links_and_done_mark_of_a_page_are_saved_together(tmp_path):
    """Seen from a second connection while the next page is fetched: the finished page is done and all its links are there."""
    path = str(tmp_path / "q.db")
    snapshots = []

    async def look(count):
        snapshots.append(rows(path))

    class One(Tree):
        concurrency = 1

    await CrawlEngine(One(), client=Client(look), obey_robots=False, tier=1, queue_path=path).run()
    assert snapshots[0] == {0: "pending"}
    assert snapshots[1] == {0: "done", 1: "pending", 2: "pending", 3: "pending"}
    assert snapshots[2] == {0: "done", 1: "done", **{k: "pending" for k in range(2, 7)}}


def test_a_queue_used_directly_still_saves_every_write(tmp_path):
    path = str(tmp_path / "q.db")
    queue = RequestQueue(path)
    queue.add(Request("https://a.example/1"))
    assert rows(path) == {1: "pending"}                        # no commit() needed
    grouped = RequestQueue(path, autocommit=False)
    grouped.add(Request("https://a.example/2"))
    assert rows(path) == {1: "pending"}
    grouped.commit()
    assert rows(path) == {1: "pending", 2: "pending"}
    grouped.add(Request("https://a.example/3"))
    grouped.close()                                            # close saves
    assert rows(path) == {1: "pending", 2: "pending", 3: "pending"}


def test_a_huge_seed_list_is_saved_in_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_module, "_MAX_GROUP", 10)
    path = str(tmp_path / "q.db")
    queue = RequestQueue(path, autocommit=False)
    for i in range(25):
        queue.add(Request(f"https://a.example/{i}"))
    assert len(rows(path)) == 20


async def test_a_duplicate_is_not_encoded(tmp_path):
    queue = RequestQueue(str(tmp_path / "q.db"))
    assert queue.add(Request("https://a.example/1"))
    assert not queue.add(Request("https://a.example/1", meta={"x": object()}, data=None))


async def test_a_cancelled_crawl_resumes_without_losing_or_repeating(tmp_path):
    path = str(tmp_path / "q.db")
    reached = asyncio.Event()

    async def stall(count):
        if count >= 20:
            reached.set()
            await asyncio.sleep(3600)

    first = Client(stall)
    task = asyncio.create_task(
        CrawlEngine(Tree(), client=first, obey_robots=False, tier=1, queue_path=path).run())
    await reached.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    done = {i for i, state in rows(path).items() if state == "done"}
    second = Client()
    await CrawlEngine(Tree(), client=second, obey_robots=False, tier=1, queue_path=path).run()
    again = {int(u.rsplit("/", 1)[1]) for u in second.fetched}
    assert len(done) >= 15 and not done & again and done | again == set(range(PAGES))
    assert set(rows(path).values()) == {"done"}


# ----------------------------------------------------------------- a killed process
CHILD = textwrap.dedent('''
    """usage: child.py WORKDIR KILL_POINT   (callback:N, storage:N, fetch:N or none)"""
    import asyncio, os, sys
    from pathlib import Path
    from omniscrape.crawler import CrawlEngine, Request, Spider
    from omniscrape.models import FetchResult

    work, kill = Path(sys.argv[1]), sys.argv[2].partition(":")
    PAGES, FAN = %d, %d
    log = open(work / "fetched.log", "a")
    items = open(work / "items.log", "a")
    count = {"fetch": 0, "callback": 0, "storage": 0}

    def step(point):
        count[point] += 1
        if kill[0] == point and count[point] == int(kill[2]):
            os._exit(9)                      # no finally, no close, no commit: as hard as a kill

    class Client:
        async def fetch(self, url, **kwargs):
            await asyncio.sleep(float(sys.argv[3]) if len(sys.argv) > 3 else 0)
            log.write(url.rsplit("/", 1)[1] + "\\n"); log.flush()
            step("fetch")
            return FetchResult(url=url, status_code=200, html="<p>page</p>")
        async def close(self):
            pass

    class Storage:
        async def write(self, item):
            items.write(str(item["page"]) + "\\n"); items.flush()
            step("storage")
        async def close(self):
            pass

    class Tree(Spider):
        name = "tree"
        start_urls = ["https://a.example/0"]
        concurrency = %d

        async def parse(self, response, selector):
            i = int(response.url.rsplit("/", 1)[1])
            yield {"page": i}
            for k in range(FAN * i + 1, FAN * i + FAN + 1):
                if k < PAGES:
                    yield Request("https://a.example/%%d" %% k)
                    await asyncio.sleep(0)
                    step("callback")         # dies with the links of this page half added

    asyncio.run(CrawlEngine(Tree(), Storage(), client=Client(), obey_robots=False, tier=1,
                            queue_path=str(work / "q.db")).run())
''') % (PAGES, FAN, CONCURRENCY)


def start_child(work: Path, kill: str, *extra: str) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": str(Path(omniscrape.__file__).resolve().parents[1])}
    return subprocess.Popen([sys.executable, str(work / "child.py"), str(work), kill, *extra], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def numbers(path: Path) -> list[int]:
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def check_resume(work: Path) -> None:
    """After a kill: resume, and nothing finished is fetched again, nothing is lost."""
    before = numbers(work / "fetched.log")
    state = rows(work / "q.db")
    done = {i for i, value in state.items() if value == "done"}
    assert done <= set(before) and done <= set(numbers(work / "items.log"))      # stored first, then marked done
    for page in done:                                                            # a done page has all its links saved
        assert all(k in state for k in range(FAN * page + 1, FAN * page + FAN + 1) if k < PAGES)
    assert start_child(work, "none").wait(timeout=60) == 0
    after = numbers(work / "fetched.log")[len(before):]
    assert not done & set(after)
    assert set(before) | set(after) == set(range(PAGES))
    assert len(after) == len(set(after)) == PAGES - len(done)
    assert set(numbers(work / "items.log")) == set(range(PAGES))
    assert rows(work / "q.db") == {i: "done" for i in range(PAGES)}


@pytest.mark.parametrize("kill", ["callback:1", "callback:17", "storage:9", "storage:31", "fetch:2", "fetch:40"])
def test_resume_after_a_hard_kill_at_a_chosen_point(tmp_path, kill):
    (tmp_path / "child.py").write_text(CHILD)
    assert start_child(tmp_path, kill).wait(timeout=60) == 9
    check_resume(tmp_path)


def test_resume_after_the_process_is_killed_from_outside(tmp_path):
    (tmp_path / "child.py").write_text(CHILD)
    child = start_child(tmp_path, "none", "0.01")
    try:
        for _ in range(3000):
            if len(numbers(tmp_path / "fetched.log")) >= 25 or child.poll() is not None:
                break
            import time

            time.sleep(0.01)
    finally:
        child.kill()
        child.wait(timeout=30)
    assert len(numbers(tmp_path / "fetched.log")) >= 25
    check_resume(tmp_path)


class Slow(Tree):
    """Gives way to others between its links, as a real callback does."""

    def __init__(self, host):
        self.start_urls, self.host = [f"https://{host}.example/0"], host

    async def parse(self, response, selector):
        async for request in super().parse(response, selector):
            request.url = request.url.replace("//a.", f"//{self.host}.")
            yield request
            await asyncio.sleep(0.001)


async def test_two_crawls_on_one_file_do_not_block_each_other(tmp_path):
    path = str(tmp_path / "q.db")
    clients = [Client(), Client()]
    engines = [CrawlEngine(Slow(host), client=client, obey_robots=False, tier=1, queue_path=path)
               for host, client in zip(("a", "b"), clients, strict=True)]
    first = asyncio.create_task(engines[0].run())
    await asyncio.sleep(0.02)
    await asyncio.wait_for(asyncio.gather(first, engines[1].run()), 20)
    assert len(clients[0].fetched) >= PAGES and len(set(rows(path))) == PAGES


def test_the_file_is_not_locked_between_writes(tmp_path):
    path = str(tmp_path / "q.db")
    queue = RequestQueue(path, autocommit=False)
    queue.add(Request("https://a.example/1"))
    other = sqlite3.connect(path, timeout=0)
    other.execute("BEGIN IMMEDIATE")                 # would be "database is locked" with a transaction left open
    other.execute("ROLLBACK")
    queue.commit()
    assert set(rows(path)) == {1}
    other.close()
    queue.close()


def test_writes_that_could_not_be_saved_are_saved_with_the_next_commit(tmp_path):
    path = str(tmp_path / "q.db")
    queue = RequestQueue(path, autocommit=False)
    queue._conn.execute("PRAGMA busy_timeout=0")
    queue.add(Request("https://a.example/1"))
    other = sqlite3.connect(path, timeout=0)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError):
        queue.commit()
    other.execute("ROLLBACK")
    other.close()
    queue.add(Request("https://a.example/2"))
    queue.commit()
    assert set(rows(path)) == {1, 2}
    queue.close()
