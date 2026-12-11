"""The opt-in LLM benchmark hook: never runs by default, needs explicit consent, aggregates cost honestly."""


import pytest

from benchmarks.adapters import OPT_IN_SUITE_TOOLS, SUITE_TOOLS, TOOLS, load_adapter
from benchmarks.adapters.omniscrape_llm_adapter import OmniScrapeLLMAdapter, build_provider
from benchmarks.common import load_corpus, read_text
from benchmarks.runner import RunContext
from benchmarks.suites import extract as extract_suite
from omniscrape.llm import Completion, LLMUsage

DOCS = [d for d in load_corpus() if d["truth"].get("type") in ("product", "article")]
pytestmark = pytest.mark.skipif(not DOCS, reason="benchmark corpus not generated")


class FakeProvider:
    name = "fake"
    model = "fake-haiku"
    max_tokens = 1000

    def __init__(self, cost=0.001):
        self.calls = 0
        self.cost = cost

    async def complete(self, system, user, schema, max_tokens=None):
        self.calls += 1
        parsed = schema.model_validate({})                      # every benchmark field is optional
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(), stop_reason="end_turn", model=self.model,
                          usage=LLMUsage(input_tokens=1000, output_tokens=50, requests=1, cost_usd=self.cost))


def doc(kind):
    d = next(d for d in DOCS if d["truth"]["type"] == kind)
    return d, read_text(d["html_path"])


def test_paid_tools_are_never_part_of_a_default_run():
    assert "omniscrape-llm" not in SUITE_TOOLS["extract"] and "omniscrape-llm-hybrid" not in SUITE_TOOLS["extract"]
    assert set(OPT_IN_SUITE_TOOLS["extract"]) <= set(TOOLS)
    default = RunContext(out_dir=None).tools_for("extract")                       # type: ignore[arg-type]
    assert not {"omniscrape-llm", "omniscrape-llm-hybrid"} & set(default)
    named = RunContext(out_dir=None, tools=["omniscrape", "omniscrape-llm"]).tools_for("extract")  # type: ignore[arg-type]
    assert named == ["omniscrape", "omniscrape-llm"]
    assert RunContext(out_dir=None, tools=["omniscrape-llm"]).tools_for("parse") == []   # type: ignore[arg-type]


def test_adapter_refuses_to_run_without_explicit_consent(monkeypatch):
    monkeypatch.delenv("OMNISCRAPE_BENCH_LLM", raising=False)
    adapter = load_adapter("omniscrape-llm")
    with pytest.raises(RuntimeError, match="OMNISCRAPE_BENCH_LLM=1"):
        adapter.prepare()


@pytest.mark.parametrize("mode,tool", [("llm", "omniscrape-llm"), ("hybrid", "omniscrape-llm-hybrid")])
def test_adapter_returns_fields_and_usage_with_a_fake_provider(monkeypatch, mode, tool):
    monkeypatch.setenv("OMNISCRAPE_BENCH_LLM", "1")
    assert load_adapter(tool).mode == mode
    fake = FakeProvider()
    adapter = OmniScrapeLLMAdapter(mode=mode, provider=fake)
    adapter.prepare()
    try:
        d, html = doc("product")
        pred = adapter.extract(html, d["truth"]["url"], "product")
        assert {"title", "price", "currency", "availability"} <= set(pred) and "_usage" in pred
        u = pred["_usage"]
        assert (u["requests"], u["cost_usd"]) in ((1, 0.001), (0, None))   # hybrid may skip the model entirely
        assert "fake-haiku" in adapter.version()
        a, ahtml = doc("article")
        assert set(adapter.extract(ahtml, a["truth"]["url"], "article")) >= {"title", "author", "published_date", "_usage"}
    finally:
        adapter._loop.close()


def test_llm_mode_always_calls_the_model_and_hybrid_may_not(monkeypatch):
    monkeypatch.setenv("OMNISCRAPE_BENCH_LLM", "1")
    d, html = next((d, read_text(d["html_path"])) for d in DOCS if d["truth"].get("structured_mode") not in (None, "none"))
    calls = {}
    for mode in ("llm", "hybrid"):
        fake = FakeProvider()
        adapter = OmniScrapeLLMAdapter(mode=mode, provider=fake)
        adapter.prepare()
        adapter.extract(html, d["truth"]["url"], d["truth"]["type"])
        adapter._loop.close()
        calls[mode] = fake.calls
    assert calls["llm"] == 1 and calls["hybrid"] <= 1


def test_suite_worker_and_usage_aggregation(monkeypatch):
    monkeypatch.setenv("OMNISCRAPE_BENCH_LLM", "1")
    adapter = OmniScrapeLLMAdapter(mode="llm", provider=FakeProvider(cost=0.002))
    adapter.prepare()
    docs = [{"id": d["id"], "html_path": d["html_path"], "url": d["truth"]["url"], "kind": d["truth"]["type"]}
            for d in DOCS[:3] if d["truth"]["type"] in ("product", "article")]
    try:
        out = extract_suite.worker(adapter, {"docs": docs})
    finally:
        adapter._loop.close()
    usage = extract_suite.llm_usage(out["results"])
    assert usage["documents_answered"] == len(docs) and usage["requests"] == len(docs)
    assert usage["input_tokens"] == 1000 * len(docs) and usage["output_tokens"] == 50 * len(docs)
    assert usage["cost_usd"] == pytest.approx(0.002 * len(docs)) and usage["models"] == ["fake-haiku"]
    assert usage["cost_usd_per_document"] == pytest.approx(0.002)


def test_unpriced_calls_leave_cost_unreported_not_zero():
    results = [{"pred": {"_usage": {"requests": 1, "input_tokens": 10, "output_tokens": 5, "cost_usd": None,
                                    "model": "m"}}},
               {"pred": {"_usage": {"requests": 1, "input_tokens": 10, "output_tokens": 5, "cost_usd": 0.01,
                                    "model": "m"}}}]
    u = extract_suite.llm_usage(results)
    assert u["cost_usd"] is None and u["cost_usd_per_document"] is None and "no known price" in u["cost_note"]
    assert extract_suite.llm_usage([])["cost_usd"] is None


def test_build_provider_uses_claude_without_fallbacks_for_the_model_under_test(monkeypatch):
    pytest.importorskip("anthropic")
    p = build_provider("claude:claude-haiku-5-5")
    assert p.model == "claude-haiku-5-5" and p.fallbacks is None and p.effort == "low"
    assert build_provider("claude-haiku-5-5").model == "claude-haiku-5-5"


def test_documents_answered_by_rules_alone_do_not_make_the_cost_unknown():
    skipped = {"pred": {"_usage": {"requests": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": None, "model": ""}}}
    paid = {"pred": {"_usage": {"requests": 1, "input_tokens": 100, "output_tokens": 10, "cost_usd": 0.004,
                                "model": "m"}}}
    u = extract_suite.llm_usage([skipped, paid, paid])
    assert u["cost_usd"] == pytest.approx(0.008) and u["documents_with_a_model_call"] == 2
    assert u["cost_usd_per_document"] == pytest.approx(0.008 / 3, abs=1e-6) and u["cost_note"] is None


def test_missing_credentials_stop_the_run_immediately_with_instructions(monkeypatch, tmp_path):
    pytest.importorskip("anthropic")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNISCRAPE_BENCH_LLM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        load_adapter("omniscrape-llm").prepare()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    adapter = load_adapter("omniscrape-llm")
    adapter.prepare()                                  # builds the provider; makes no request
    adapter._loop.close()


def test_a_run_where_every_document_failed_is_reported_as_failed(monkeypatch):
    class Boom(FakeProvider):
        async def complete(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setenv("OMNISCRAPE_BENCH_LLM", "1")
    adapter = OmniScrapeLLMAdapter(mode="llm", provider=Boom())
    adapter.prepare()
    d = DOCS[0]
    docs = [{"id": d["id"], "html_path": d["html_path"], "url": d["truth"]["url"], "kind": d["truth"]["type"],
             "fields": d["truth"]["fields"], "split": d["split"], "mode": "none"}]
    try:
        out = extract_suite.worker(adapter, {"docs": docs})
    finally:
        adapter._loop.close()
    assert out["results"][0]["error"].startswith("RuntimeError")
