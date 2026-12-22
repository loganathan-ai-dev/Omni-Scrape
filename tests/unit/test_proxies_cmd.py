"""``omniscrape proxies check`` and the ``--proxies`` helpers, against local proxies. Credentials are made up."""

import os
import stat
import subprocess
import sys

import click
import pytest
from click.testing import CliRunner

from omniscrape.cli.proxies_cmd import ENV_FILE, build_pool, proxies, proxy_options
from tests.unit.proxy_helpers import SITE, Origin, Proxy, closed_port_line, spellings


@pytest.fixture(scope="module")
def setup():
    origin = Origin()
    good, deny = Proxy(origin.port), Proxy(origin.port, mode="deny")
    yield good, deny
    good.close()
    deny.close()
    origin.close()


def run(*args):
    return CliRunner().invoke(proxies, ["check", *args], env={"COLUMNS": "200"})


def shown(result):
    return result.output + str(result.exception or "") + getattr(result, "stderr", "")


def test_check_reports_working_and_dead_proxies_and_writes_the_good_ones(setup, tmp_path):
    good, deny = setup
    source = tmp_path / "list.txt"
    dead = closed_port_line()
    source.write_text(f"# list\n{good.line}\n{deny.line}\n{dead}\n", encoding="utf-8")
    output = tmp_path / "good.txt"
    result = run(str(source), "--url", f"{SITE}/", "--timeout", "10", "-o", str(output))
    text = shown(result)
    assert result.exit_code == 0, text
    assert "Working" in text and "407" in text and "cannot connect" in text and "Latency" in text
    assert "holds proxy passwords" in " ".join(text.split())
    assert output.read_text(encoding="utf-8") == good.line + "\n"
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
    for needle in spellings():
        assert needle not in text


def test_check_with_a_site_that_says_403_counts_the_proxy_as_working(setup, tmp_path):
    good, _ = setup
    source = tmp_path / "list.txt"
    source.write_text(good.line + "\n", encoding="utf-8")
    result = run(str(source), "--url", f"{SITE}/forbidden")
    assert result.exit_code == 0 and "site answered 403" in shown(result)


def test_check_limit_and_no_working_proxy(tmp_path):
    source = tmp_path / "list.txt"
    source.write_text(f"{closed_port_line()}\n{closed_port_line()}\n{closed_port_line()}\n", encoding="utf-8")
    output = tmp_path / "good.txt"
    result = run(str(source), "--url", f"{SITE}/", "--limit", "2", "-o", str(output))
    text = shown(result)
    assert result.exit_code == 1 and output.read_text(encoding="utf-8") == ""
    assert "Checked" in text and "dead: cannot connect" in text
    assert " 2 " in next(line for line in text.splitlines() if "Checked" in line)


def test_check_refuses_bad_files_without_showing_them(tmp_path):
    source = tmp_path / "list.txt"
    source.write_text(f"tester:{spellings()[0]}@nowhere\n", encoding="utf-8")
    result = run(str(source))
    assert result.exit_code == 1 and "line 1" in shown(result) and spellings()[0] not in shown(result)
    source.write_text("# empty\n", encoding="utf-8")
    assert run(str(source)).exit_code == 1
    assert run(str(tmp_path / "missing.txt")).exit_code == 1
    source.write_text("203.0.113.5:8080\n", encoding="utf-8")
    assert run(str(source), "-o", str(source)).exit_code == 2
    assert source.read_text(encoding="utf-8") == "203.0.113.5:8080\n"


@click.command()
@click.option("--proxy", default=None)
@proxy_options
def demo(proxy, proxies_file, proxy_strategy):
    pool = build_pool(proxies_file, proxy_strategy, proxy)
    click.echo("none" if pool is None else f"{len(pool.proxies)} {pool.strategy}")


def test_proxies_options_and_the_environment_variable(tmp_path, monkeypatch):
    source = tmp_path / "list.txt"
    source.write_text("203.0.113.5:8080\n203.0.113.6:8080\n", encoding="utf-8")
    runner = CliRunner()
    monkeypatch.delenv(ENV_FILE, raising=False)
    assert runner.invoke(demo, []).output == "none\n"
    assert runner.invoke(demo, ["--proxies", str(source), "--proxy-strategy", "latency"]).output == "2 latency\n"
    both = runner.invoke(demo, ["--proxies", str(source), "--proxy", "203.0.113.9:1"])
    assert both.exit_code == 2 and "not both" in both.output
    assert runner.invoke(demo, ["--proxies", str(source), "--proxy-strategy", "nope"]).exit_code == 2
    monkeypatch.setenv(ENV_FILE, str(source))
    assert runner.invoke(demo, []).output == "2 round_robin\n"
    assert runner.invoke(demo, ["--proxy", "203.0.113.9:1"]).output == "none\n"     # an explicit --proxy wins
    monkeypatch.setenv(ENV_FILE, str(tmp_path / "missing.txt"))
    assert runner.invoke(demo, []).exit_code == 1


def test_importing_the_module_stays_cheap_and_knows_every_strategy():
    from omniscrape.cli import proxies_cmd
    from omniscrape.fetchers.pool import STRATEGIES

    assert proxies_cmd.STRATEGIES == STRATEGIES
    code = ("import sys, omniscrape.cli.proxies_cmd; "
            "print(sorted(m for m in ('curl_cffi', 'playwright', 'pydantic', 'omniscrape.fetchers') if m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout == "[]\n"
