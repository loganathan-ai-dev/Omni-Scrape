"""``--proxies`` on get, extract and crawl, and the ``proxies`` group, through local proxies. Credentials are made up."""

import json

from click.testing import CliRunner

from omniscrape.cli.main import cli
from tests.unit.proxy_helpers import SITE, Origin, Proxy, closed_port_line, spellings


def test_get_extract_and_crawl_go_through_the_proxy_file(tmp_path, monkeypatch):
    monkeypatch.delenv("OMNISCRAPE_PROXIES_FILE", raising=False)
    origin = Origin(pages=12)
    good = Proxy(origin.port)
    listing, schema, out = tmp_path / "list.txt", tmp_path / "s.json", tmp_path / "o.jsonl"
    listing.write_text(f"{closed_port_line()}\n{good.line}\n", encoding="utf-8")
    schema.write_text(json.dumps({"title": "h1"}), encoding="utf-8")
    runner = CliRunner()
    try:
        results = [
            runner.invoke(cli, ["get", f"{SITE}/", "--tier", "1", "--proxies", str(listing), "-f", "text"]),
            runner.invoke(cli, ["extract", f"{SITE}/", "--schema", str(schema), "--tier", "1", "--proxies", str(listing)]),
            runner.invoke(cli, ["crawl", f"{SITE}/page/0", "--max-pages", "12", "-o", str(out), "--proxies", str(listing)]),
        ]
        assert [r.exit_code for r in results] == [0, 0, 0]
        assert len(out.read_text(encoding="utf-8").splitlines()) == 12 and len(good.served) >= 14
        assert not any(needle in r.output for r in results for needle in spellings())
        both = runner.invoke(cli, ["get", f"{SITE}/", "--proxies", str(listing), "--proxy", good.line])
        assert both.exit_code == 2 and "not both" in both.output
        assert runner.invoke(cli, ["proxies", "check", str(listing), "--url", f"{SITE}/"]).exit_code == 0
        # a bad proxy file must not cost the output of an earlier crawl
        listing.write_text("nonsense\n", encoding="utf-8")
        assert runner.invoke(cli, ["crawl", f"{SITE}/page/0", "-o", str(out), "--proxies", str(listing)]).exit_code == 1
        assert len(out.read_text(encoding="utf-8").splitlines()) == 12
    finally:
        good.close()
        origin.close()
