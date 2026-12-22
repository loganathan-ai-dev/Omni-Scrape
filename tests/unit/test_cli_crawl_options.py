"""``omniscrape crawl``: rendering default, browser budget and resume options."""

from click.testing import CliRunner

from omniscrape.cli.main import cli


def test_crawl_cli_renders_by_default_and_passes_the_resume_options(monkeypatch, tmp_path):
    import omniscrape.crawler as crawler_module
    from omniscrape.crawler.engine import CrawlStats

    seen = {}

    class FakeEngine:
        queue_path = "q.db"

        def __init__(self, spider, **kw):
            seen.update(kw, allowed=spider.allowed_domains)

        async def run(self):
            return CrawlStats(already_finished=seen["retry_failed"])

    monkeypatch.setattr(crawler_module, "CrawlEngine", FakeEngine)
    out = str(tmp_path / "out.jsonl")
    result = CliRunner().invoke(cli, ["crawl", "https://www.x.test/", "-o", out])
    assert result.exit_code == 0, result.output
    assert seen["tier"] is None and seen["max_browser_pages"] is None and not seen["resume"] and seen["allowed"] == ["www.x.test"]
    result = CliRunner().invoke(cli, ["crawl", "https://x.test/", "-o", out, "--retry-failed", "--tier", "1",
                                      "--max-browser-pages", "3"])
    assert result.exit_code == 0, result.output
    assert seen["resume"] and seen["use_checkpoint"] and seen["retry_failed"]
    assert (seen["tier"], seen["max_browser_pages"]) == (1, 3)
