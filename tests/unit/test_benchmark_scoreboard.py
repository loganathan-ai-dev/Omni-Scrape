"""The scoreboard: verdict maths, what counts as "not measured", turn taking, suite registration, adapters and worker
processes. Nothing here needs Scrapling or Crawl4AI (they are absent in CI)."""

import json
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from benchmarks import runner
from benchmarks import scoreboard as sb
from benchmarks.adapters import SUITE_TOOLS, TOOLS, load_adapter
from benchmarks.adapters.base import ToolAdapter
from benchmarks.report.build import SUITE_TITLES, flatten
from benchmarks.runner import ALL_SUITES, RunContext, WrongCheckout, run_process, use_this_checkout, worker_env

ROOT = Path(__file__).resolve().parents[2]
LAB_SUITES = ["crawl_multi", "crawl_js", "crawl_resume", "crawl_focus", "crawl_proxy"]
FIVE = [10.0, 10.2, 9.8, 10.1, 9.9]


# ----------------------------------------------------------------- verdict maths
def test_a_win_needs_a_lead_over_twice_the_spread():
    spread = sb.verdict(FIVE, FIVE, True)["spread"]
    assert spread == pytest.approx(0.158, abs=0.001)
    assert sb.verdict([v + 2.5 * spread for v in FIVE], FIVE, True)["verdict"] == "win"
    assert sb.verdict([v + 1.5 * spread for v in FIVE], FIVE, True)["verdict"] == "tie"
    assert sb.verdict([v - 2.5 * spread for v in FIVE], FIVE, True)["verdict"] == "lose"


def test_lower_is_better_turns_the_sign_and_the_larger_spread_counts():
    result = sb.verdict([5.0] * 5, FIVE, False)
    assert result["verdict"] == "win" and result["lead"] == pytest.approx(5.0)
    noisy = [4.0, 16.0, 10.0, 7.0, 13.0]                       # one noisy tool is enough to call it a tie
    assert sb.verdict(FIVE, noisy, True)["verdict"] == "tie"


def test_identical_deterministic_numbers_tie_and_a_fixed_difference_decides():
    assert sb.verdict([1.0] * 5, [1.0] * 5, True) == {"verdict": "tie", "lead": 0.0, "spread": 0.0, "ours": 1.0,
                                                      "theirs": 1.0, "within_noise": False}
    assert sb.verdict([0.983] * 5, [0.834] * 5, True)["verdict"] == "win"
    assert sb.verdict([3.0] * 5, [0.0] * 5, False)["verdict"] == "lose"


def test_leads_close_to_the_threshold_are_flagged_as_within_noise():
    spread = sb.verdict(FIVE, FIVE, True)["spread"]
    marginal = sb.verdict([v + 3 * spread for v in FIVE], FIVE, True)
    assert marginal["verdict"] == "win" and marginal["within_noise"]
    assert not sb.verdict([v + 10 * spread for v in FIVE], FIVE, True)["within_noise"]
    assert sb.verdict(FIVE, FIVE, True)["within_noise"]


# ----------------------------------------------------------------- not measured is never a win
def crawl_samples(**entry):
    base = {"ok": True, "cold_pages_per_sec": 100.0, "coverage": 1.0, "steady_coverage": 1.0,
            "steady_pages_per_sec": 100.0, "peak_rss_mb": 50.0, "steady_peak_rss_mb": 60.0, "robots_violations": 0,
            "duplicate_requests": 0, "flaky_seen": 4, "flaky_recovered": 4}
    return [{**base, **entry} for _ in range(5)]


def rows_for(ours, scrapling, crawl4ai=None, suite="crawl"):
    samples = {suite: {"omniscrape": ours, "scrapling": scrapling, "crawl4ai": crawl4ai or scrapling}}
    return {(r["score"], r["rival"]): r for r in sb.build_rows(samples, 5, suites=[suite])}


@pytest.mark.parametrize("broken", [{"ok": False, "error": "timeout after 900s"}, {"coverage": 0.4, "steady_coverage": 0.4}])
def test_a_rival_that_failed_or_did_not_do_the_work_is_not_measured(broken):
    rows = rows_for(crawl_samples(), crawl_samples(cold_pages_per_sec=1.0, **broken))
    row = rows[("crawl, cold start: pages per second", "scrapling")]
    assert row["verdict"] == "not measured" and "scrapling" in row["reason"]
    if not broken.get("ok", True):
        assert {r["verdict"] for (_, rival), r in rows.items() if rival == "scrapling"} == {"not measured"}
    else:                                                       # its coverage is still a score it can lose
        assert rows[("crawl: coverage", "scrapling")]["verdict"] == "win"


def test_a_large_crawl_that_failed_says_why():
    entry = {"ok": True, "coverage": 1.0, "cold_pages_per_sec": 1.0, "steady_error": "timeout after 900s"}
    row = rows_for(crawl_samples(), [entry] * 5)[("crawl, steady: pages per second", "scrapling")]
    assert row["verdict"] == "not measured" and "timeout after 900s" in row["reason"]


def test_one_failed_run_or_too_few_runs_is_enough_to_not_measure():
    flaky = crawl_samples()
    flaky[3] = {"ok": False, "error": "crashed"}
    for samples in (flaky, crawl_samples()[:4], []):
        row = rows_for(crawl_samples(), samples)[("crawl: coverage", "scrapling")]
        assert row["verdict"] == "not measured" and row["reason"]


def test_our_own_failure_is_not_measured_and_shows_why():
    row = rows_for(crawl_samples(ok=False, error="boom"), crawl_samples())[("crawl: coverage", "scrapling")]
    assert row["verdict"] == "not measured" and "omniscrape failed: boom" in row["reason"]
    assert row["theirs"] == 1.0


def test_a_missing_value_is_not_measured():
    entry = {"ok": True, "pages_to_goal": None, "found_in_budget": 0.0}
    good = {"ok": True, "pages_to_goal": 25, "found_in_budget": 1.0}
    rows = rows_for([entry] * 5, [good] * 5, suite="crawl_focus")
    assert rows[("focused crawl: pages to find 20 relevant", "scrapling")]["verdict"] == "not measured"
    assert rows[("focused crawl: found in the first quarter", "scrapling")]["verdict"] == "lose"


def test_an_unsupported_feature_has_a_row_with_the_reason():
    rows = {(r["score"], r["rival"]): r for r in sb.build_rows({}, 5, suites=["parse", "markdown"])}
    assert rows[("parse: documents per second", "crawl4ai")]["verdict"] == "not supported"
    assert "selection API" in rows[("parse: documents per second", "crawl4ai")]["reason"]
    assert rows[("markdown: main-content F1", "scrapling")]["verdict"] == "not supported"
    assert rows[("markdown: main-content F1", "crawl4ai")]["rival_tool"] == "crawl4ai-fit"
    assert rows[("markdown: ms per page", "crawl4ai")]["rival_tool"] == "crawl4ai"


def test_table_and_summary_name_every_verdict_and_reason():
    rows = sb.build_rows({}, 5, suites=["parse"])
    text = sb.format_table(rows)
    assert "not supported: 3" in text and "not measured: 3" in text and "crawl4ai: no standalone parser" in text
    assert sb.summary(rows)["win"] == 0


def test_two_runs_disagree_only_outside_the_noise():
    a = [{"score": "s", "rival": "r", "verdict": "win", "within_noise": False},
         {"score": "t", "rival": "r", "verdict": "win", "within_noise": True}]
    b = [{"score": "s", "rival": "r", "verdict": "tie", "within_noise": False},
         {"score": "t", "rival": "r", "verdict": "lose", "within_noise": False}]
    assert sb.disagreements(a, b) == ["s vs r: win then tie"]
    assert sb.disagreements(a, a) == []


# ----------------------------------------------------------------- running
def test_tools_take_turns_and_a_failed_tool_is_not_run_again(monkeypatch, tmp_path):
    order = []

    def run(ctx):
        tool = ctx.tools[0]
        order.append(tool)
        assert ctx.single
        return {"tools": {tool: {"ok": tool != "crawl4ai", "error": "boom", "samples": "dropped"}}}

    monkeypatch.setattr(sb, "import_module", lambda name: types.SimpleNamespace(run=run))
    samples = sb.run_suite("crawl", ["omniscrape", "scrapling", "crawl4ai"], 5, True, "none", tmp_path, say=lambda m: None)
    assert order[:4] == ["omniscrape", "scrapling", "crawl4ai", "scrapling"]        # the order rotates every round
    assert order.count("crawl4ai") == 1 and order.count("omniscrape") == order.count("scrapling") == 5
    assert "samples" not in samples["omniscrape"][0]


def test_a_suite_that_raises_counts_as_a_failed_run(monkeypatch, tmp_path):
    def run(ctx):
        raise RuntimeError("lab did not start")

    monkeypatch.setattr(sb, "import_module", lambda name: types.SimpleNamespace(run=run))
    samples = sb.run_suite("crawl", ["omniscrape"], 5, True, "none", tmp_path, say=lambda m: None)
    assert samples["omniscrape"] == [{"ok": False, "error": "RuntimeError: lab did not start"}]


def test_fewer_than_five_runs_and_unknown_suites_are_refused(tmp_path):
    with pytest.raises(ValueError, match="at least 5"):
        sb.scoreboard(runs=3, out_dir=tmp_path)
    with pytest.raises(ValueError, match="live"):
        sb.scoreboard(["live"], out_dir=tmp_path)


# ----------------------------------------------------------------- registration and adapters
def test_every_suite_is_registered_everywhere():
    for suite in ALL_SUITES:
        assert suite in SUITE_TOOLS and suite in SUITE_TITLES, suite
        assert (ROOT / "benchmarks" / "suites" / f"{suite}.py").exists(), suite
    assert set(LAB_SUITES) <= set(sb.SCOREBOARD_SUITES) <= set(ALL_SUITES)
    names = [s.name for s in sb.SCORES]
    assert len(names) == len(set(names))
    assert {s.category for s in sb.SCORES} == {"speed", "memory", "accuracy"}


def test_every_rival_either_takes_part_in_a_scoreboard_suite_or_says_why_not():
    for score in sb.SCORES:
        for rival in sb.RIVALS:
            tool = score.rival_tool(rival)
            assert tool in TOOLS
            reason = load_adapter(tool).unsupported.get(score.suite)
            assert bool(reason) != (tool in SUITE_TOOLS[score.suite]), (score.suite, tool)


def test_adapters_implement_what_they_claim():
    methods = {"crawl": "crawl", "render": "render", "crawl_multi": "crawl_sites", "crawl_js": "crawl_js",
               "crawl_resume": "crawl_resumable", "crawl_focus": "crawl_focus", "crawl_proxy": "crawl_proxy",
               "parse": "select_texts", "adaptive": "adaptive_find", "markdown": "markdown"}
    for tool in ("omniscrape", "scrapling", "crawl4ai"):
        adapter = load_adapter(tool)
        for suite, method in methods.items():
            if tool in SUITE_TOOLS[suite]:
                assert suite in adapter.suites, (tool, suite)
                assert getattr(type(adapter), method) is not getattr(ToolAdapter, method), (tool, method)
            else:
                assert suite in adapter.unsupported, (tool, suite)


def test_loading_adapters_imports_no_rival_package():
    code = ("import sys\nfrom benchmarks.adapters import load_adapter\n"
            "[load_adapter(t) for t in ('omniscrape', 'scrapling', 'crawl4ai', 'crawl4ai-fit')]\n"
            "import benchmarks.scoreboard\n"
            "bad = {'scrapling', 'crawl4ai', 'aiohttp'} & set(sys.modules)\nassert not bad, bad\n")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, env=worker_env("parsers"))


def test_crawl4ai_crawls_without_a_rate_limiter_or_memory_gate(monkeypatch):
    """Its default dispatcher delays each domain and stops starting pages when the machine uses 90% of its memory."""
    seen = {}
    fake = types.ModuleType("crawl4ai.async_dispatcher")
    fake.SemaphoreDispatcher = lambda **kw: seen.setdefault("batch", kw)
    fake.MemoryAdaptiveDispatcher = lambda **kw: seen.setdefault("stream", kw)
    monkeypatch.setitem(sys.modules, "crawl4ai", types.ModuleType("crawl4ai"))
    monkeypatch.setitem(sys.modules, "crawl4ai.async_dispatcher", fake)
    from benchmarks.adapters.crawl4ai_adapter import _dispatcher, _stream_dispatcher

    _dispatcher(8)
    _stream_dispatcher(4)
    assert seen["batch"]["rate_limiter"] is None and seen["batch"]["semaphore_count"] == 8
    assert seen["stream"]["rate_limiter"] is None and seen["stream"]["memory_threshold_percent"] > 100


def test_our_crawl_adapter_always_names_the_fetch_tier(monkeypatch, tmp_path):
    """The engine's default tier changes; the HTTP rows must stay plain HTTP and only the JavaScript crawl may escalate."""
    from omniscrape.crawler import engine as engine_module

    tiers = []

    class Engine:
        def __init__(self, spider, **kwargs):
            tiers.append(kwargs["tier"])

        async def run(self):
            return None

    monkeypatch.setattr(engine_module, "CrawlEngine", Engine)
    adapter, url, work = load_adapter("omniscrape"), "http://127.0.0.1:1/", str(tmp_path)
    adapter.crawl(url, 1, 1, True, work)                                    # the crawl and live suites
    adapter.crawl_sites([url], 1, 1, 1, work)
    adapter.crawl_resumable(url, 1, 1, work)
    adapter.crawl_focus(url, ["solar"], 1, 1, work)
    adapter.crawl_proxy([url], ["http://u:made-up@127.0.0.1:2"], 1, 1, work)
    assert tiers == [1] * 5
    adapter.crawl_js(url, 1, 1, work)
    assert tiers[-1] is None


def test_lab_numbers_reach_the_report():
    run = {"suites": {"crawl_resume": {"tools": {"omniscrape": {"ok": True, "lost_pages": 0, "repeated_pages": 2}}}}}
    assert ("crawl_resume", "omniscrape", "repeated_pages", 2) in set(flatten(run))


# ----------------------------------------------------------------- worker processes
def test_workers_import_omniscrape_from_this_checkout_and_use_no_system_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("NO_PROXY", "example.invalid")
    env = worker_env("omniscrape")
    assert env["PYTHONPATH"].split(";" if sys.platform == "win32" else ":")[0] == str(ROOT / "src")
    assert not {k.lower() for k in env} & {"http_proxy", "https_proxy", "no_proxy", "all_proxy"}
    assert str(ROOT / "src") not in worker_env("crawl4ai")["PYTHONPATH"]


def test_a_real_worker_records_the_checkout_and_commit_it_measured(tmp_path):
    """Even when another copy is installed: the file imported must be under this repository's src."""
    ctx = RunContext(out_dir=tmp_path, isolation="none", quick=True)
    result = ctx.run_worker("omniscrape", "parse", {"docs": [], "repeats": 1}, timeout=120)
    assert result["ok"], result.get("error")
    assert (ROOT / "src") in Path(result["source"]).resolve().parents and result["commit"] is not None


@pytest.mark.parametrize("source", ["elsewhere/src/omniscrape/__init__.py", None])
def test_a_run_that_measured_another_copy_fails_loudly(monkeypatch, tmp_path, source):
    wrong = str(tmp_path / source) if source else None

    def fake(cmd, env, timeout, stderr_path, kill_when=None):
        Path(cmd[-1]).write_text(json.dumps({"ok": True, "source": wrong}), encoding="utf-8")
        return "exited", "", 0

    monkeypatch.setattr(runner, "run_process", fake)
    ctx = RunContext(out_dir=tmp_path, isolation="none")
    with pytest.raises(WrongCheckout, match="imported omniscrape from"):
        ctx.run_worker("omniscrape", "parse", {})
    assert ctx.run_worker("scrapling", "parse", {})["ok"]          # a rival is not expected to import it
    # and the scoreboard does not turn it into one failed sample among others
    monkeypatch.setattr(sb, "import_module",
                        lambda name: types.SimpleNamespace(run=lambda c: c.run_worker("omniscrape", "parse", {})))
    with pytest.raises(WrongCheckout):
        sb.run_suite("crawl", ["omniscrape"], 5, True, "none", tmp_path, say=lambda m: None)


def test_the_orchestrator_imports_this_checkout_too(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(ROOT / "src")])
    use_this_checkout()
    assert sys.path[0] == str(ROOT / "src")
    monkeypatch.setitem(sys.modules, "omniscrape", types.SimpleNamespace(__file__=str(tmp_path / "__init__.py")))
    with pytest.raises(WrongCheckout):
        use_this_checkout()


@pytest.mark.parametrize("how", ["timeout", "killed"])
def test_a_worker_and_its_children_can_be_stopped(tmp_path, how):
    psutil = pytest.importorskip("psutil")
    pid_file = tmp_path / "child.pid"
    code = ("import subprocess, sys, time\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(c.pid))\ntime.sleep(60)\n")
    started = time.monotonic()
    ready = lambda: pid_file.exists() and pid_file.read_text() != ""          # noqa: E731
    outcome, _, _ = run_process([sys.executable, "-c", code], worker_env("parsers"), 3 if how == "timeout" else 40,
                                tmp_path / "err.txt", None if how == "timeout" else ready)
    assert outcome == how and time.monotonic() - started < 30
    child = int(pid_file.read_text())
    for _ in range(100):
        if not psutil.pid_exists(child):
            break
        time.sleep(0.05)
    assert not psutil.pid_exists(child)
