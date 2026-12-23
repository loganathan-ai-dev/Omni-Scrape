"""``omniscrape crawl --focus / --stop-after-matches / --proxy-data-limit``: what reaches the engine. No network."""

import pytest
from click.testing import CliRunner

import omniscrape.crawler
from omniscrape.cli.main import _parse_size, cli
from omniscrape.crawler.engine import CrawlStats

PROXY = "http://10.0.0.1:8080"


@pytest.fixture
def made(monkeypatch):
    """The options of the engine the command creates; the crawl itself is empty."""
    seen = {}

    class Engine:
        def __init__(self, spider, **options):
            seen.update(options)

        async def run(self):
            stats = CrawlStats()
            stats.data_limit_reached = seen.get("client") is not None
            return stats

    monkeypatch.setattr(omniscrape.crawler, "CrawlEngine", Engine)
    monkeypatch.delenv("OMNISCRAPE_PROXIES_FILE", raising=False)
    return seen


def crawl(tmp_path, *options):
    return CliRunner().invoke(cli, ["crawl", "https://a.example/", "-o", str(tmp_path / "o.jsonl"), *options])


@pytest.mark.parametrize("text, size", [("500", 500), ("500MB", 500_000_000), ("1.5gb", 1_500_000_000), ("2 GiB", 2 * 1024**3), ("1k", 1000)])
def test_sizes(text, size):
    assert _parse_size(None, None, text) == size


@pytest.mark.parametrize("text", ["", "0", "-5MB", "MB", "5 apples", "1e9"])
def test_not_a_size(tmp_path, made, text):
    ran = crawl(tmp_path, "--proxy-data-limit", text)
    assert ran.exit_code == 2 and "not a size" in ran.stderr


def test_focus_keywords_reach_the_engine(tmp_path, made):
    ran = crawl(tmp_path, "--focus", "running shoes, boots", "--focus", "sandals", "--stop-after-matches", "5")
    assert ran.exit_code == 0, ran.output
    assert made["focus"] == ["running shoes", "boots", "sandals"] and made["stop_after_matches"] == 5
    assert crawl(tmp_path).exit_code == 0 and made["focus"] is None


@pytest.mark.parametrize("options, said", [
    (["--stop-after-matches", "5"], "needs --focus"), (["--focus", " , "], "needs a keyword"),
    (["--proxy-data-limit", "1MB"], "needs proxies"),
])
def test_options_that_need_another(tmp_path, made, options, said):
    ran = crawl(tmp_path, *options)
    assert ran.exit_code == 2 and said in ran.stderr and not made


def test_the_data_limit_reaches_the_pool_and_is_reported(tmp_path, made):
    proxies = tmp_path / "list.txt"
    proxies.write_text(PROXY)
    ran = crawl(tmp_path, "--proxies", str(proxies), "--proxy-data-limit", "1MB")
    assert ran.exit_code == 0, ran.output
    assert made["client"].proxy_pool.max_bytes == 1_000_000
    assert "proxy data limit" in ran.stderr and ran.stdout == ""
