"""extract_llm with a scripted fake provider: retries, refusals, cache, budget, hybrid skipping, lifecycle."""

import asyncio
import json
from types import SimpleNamespace
from typing import Optional

import pytest
from pydantic import BaseModel, ValidationInfo, field_validator

import omniscrape.llm.pipeline as pipe
from omniscrape.client import build_scrape_result
from omniscrape.exceptions import (
    BlockedError,
    ConfigError,
    LLMBudgetError,
    LLMOutputError,
    LLMProviderError,
    LLMRefusalError,
    ServerError,
)
from omniscrape.llm import (
    Completion,
    LLMBudget,
    LLMCache,
    LLMUsage,
    build_prompt,
    build_retry_user,
    extract_llm,
    extract_llm_many,
    extract_llm_sync,
)
from omniscrape.llm.prompts import EXTRACT_SYSTEM
from omniscrape.models import FetchResult

LD = ('{"@context":"https://schema.org","@type":"Product","name":"Mug",'
      '"offers":{"@type":"Offer","price":"9.5","priceCurrency":"USD"}}')


def html(n=0, body="A sturdy mug."):
    return (f'<html><head><title>Mug {n}</title><script type="application/ld+json">{LD}</script></head>'
            f"<body><h1>Mug {n}</h1><p>{body}</p></body></html>")


class Mug(BaseModel):
    name: str
    price: float
    material: str


class Plain(BaseModel):
    title: str
    summary: str


USAGE = LLMUsage(input_tokens=9_000, output_tokens=1_000, requests=1, cost_usd=0.01)


def ok(**data):
    def make(schema):
        parsed = schema.model_validate(data)
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(by_alias=True), usage=USAGE,
                          stop_reason="end_turn", model="fake-1")
    return make


def bad(error="bad json"):
    return Completion(error=error, raw_text="{", usage=USAGE, stop_reason="end_turn", model="fake-1")


def trunc():
    return Completion(raw_text='{"material": "ste', usage=USAGE, stop_reason="max_tokens", model="fake-1")


def refuse():
    return Completion(refusal="cyber", usage=USAGE, stop_reason="refusal", model="fake-1")


class Fake:
    name = "fake"
    model = "fake-1"
    max_tokens = 1000
    max_output_tokens = 4000

    def __init__(self, *script):
        self.script = list(script) or [ok(material="stoneware")]
        self.calls = []
        self.closed = 0
        self.inflight = 0
        self.peak = 0
        self.gate: Optional[asyncio.Event] = None

    async def complete(self, system, user, schema, max_tokens=None):
        self.calls.append(SimpleNamespace(system=system, user=user, schema=schema, max_tokens=max_tokens,
                                          loop=asyncio.get_running_loop()))
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            if self.gate is not None:
                if self.inflight >= 4:
                    self.gate.set()
                await self.gate.wait()
            await asyncio.sleep(0)
            if isinstance(step, Exception):
                raise step
            return step(schema) if callable(step) else step
        finally:
            self.inflight -= 1

    async def aclose(self):
        self.closed += 1


async def test_valid_first_try_sends_only_missing_fields():
    p = Fake()
    r = await extract_llm(html(), Mug, provider=p, url="https://s.com/p")
    assert r.data == Mug(name="Mug", price=9.5, material="stoneware")
    assert r.fields_from_rules == ["name", "price"] and r.fields_from_llm == ["material"]
    c = p.calls[0]
    assert len(p.calls) == 1 and c.system == EXTRACT_SYSTEM and list(c.schema.model_fields) == ["material"]
    assert "A sturdy mug." in c.user and "A sturdy mug." not in c.system
    assert 'Fields to fill from the page: ["material"]' in c.user and '"name":"Mug"' in c.user
    assert r.usage.requests == 1 and not r.cached and r.provider == "fake" and r.requested_model == "fake-1"


async def test_retry_after_invalid_output_then_success():
    p = Fake(bad("not json at all"), ok(material="stoneware"))
    r = await extract_llm(html(), Mug, provider=p)
    assert len(p.calls) == 2 and r.usage.requests == 2 and r.usage.input_tokens == 18_000
    page = build_scrape_result(FetchResult(url="", status_code=200, html=html()))
    first = build_prompt(page, fields=["material"], known={"name": "Mug", "price": 9.5})
    assert p.calls[1].user == build_retry_user(first, "not json at all")


async def test_retry_then_failure_raises_with_details():
    p = Fake(bad("e1"), bad("e2"))
    with pytest.raises(LLMOutputError) as info:
        await extract_llm(html(), Mug, provider=p)
    assert len(p.calls) == 2 and info.value.details["usage"]["requests"] == 2 and info.value.details["raw_text"] == "{"


async def test_truncated_output_retries_once_with_a_bigger_limit():
    p = Fake(trunc, ok(material="stoneware"))
    p.script[0] = trunc()
    r = await extract_llm(html(), Mug, provider=p)
    assert [c.max_tokens for c in p.calls] == [None, 2000] and p.calls[0].user == p.calls[1].user
    assert r.data.material == "stoneware"


async def test_truncated_without_a_ceiling_raises_after_one_call():
    p = Fake(trunc())
    del Fake.max_output_tokens
    try:
        with pytest.raises(LLMOutputError):
            await extract_llm(html(), Mug, provider=p)
    finally:
        Fake.max_output_tokens = 4000
    assert len(p.calls) == 1


async def test_context_window_exceeded_is_not_retried():
    p = Fake(Completion(raw_text="", usage=USAGE, stop_reason="model_context_window_exceeded"))
    with pytest.raises(LLMOutputError, match="max_input_tokens"):
        await extract_llm(html(), Mug, provider=p)
    assert len(p.calls) == 1


async def test_refusal_raises_and_records_usage():
    b = LLMBudget()
    p = Fake(refuse())
    with pytest.raises(LLMRefusalError) as info:
        await extract_llm(html(), Mug, provider=p, budget=b)
    assert len(p.calls) == 1 and b.usage.requests == 1 and info.value.details["usage"]["requests"] == 1
    p = Fake(bad(), refuse())
    with pytest.raises(LLMRefusalError):
        await extract_llm(html(), Mug, provider=p)
    assert len(p.calls) == 2


async def test_provider_error_propagates_and_releases_the_reservation():
    b = LLMBudget(max_tokens=1_000_000)
    with pytest.raises(LLMProviderError):
        await extract_llm(html(), Mug, provider=Fake(LLMProviderError("down", retryable=True)), budget=b)
    assert b._reserved == 0 and b._inflight == 0


async def test_merged_result_failing_the_full_schema_retries_with_that_error():
    class Strict(BaseModel):
        name: str
        price: float
        material: str

        @field_validator("material")
        @classmethod
        def not_unknown(cls, v: str, info: ValidationInfo) -> str:
            if v == "unknown":
                raise ValueError("material must be a real material")
            return v

    p = Fake(ok(material="unknown"), ok(material="stoneware"))
    r = await extract_llm(html(), Strict, provider=p)
    assert len(p.calls) == 2 and "material must be a real material" in p.calls[1].user
    assert r.data.material == "stoneware"


async def test_hybrid_skips_the_model_when_rules_fill_the_schema():
    class Done(BaseModel):
        name: str
        price: float

    p = Fake(RuntimeError("must not be called"))
    r = await extract_llm(html(), Done, provider=p)
    assert p.calls == [] and r.usage.requests == 0 and r.fields_from_llm == [] and r.data.price == 9.5


async def test_rules_failing_a_model_validator_fall_back_to_the_model():
    from pydantic import model_validator

    class Picky(BaseModel):
        name: str
        price: float

        @model_validator(mode="after")
        def cheap(self):
            raise ValueError("never valid from rules")

    p = Fake(RuntimeError("model asked"))
    with pytest.raises(RuntimeError, match="model asked"):
        await extract_llm(html(), Picky, provider=p)
    assert len(p.calls) == 1 and list(p.calls[0].schema.model_fields) == ["name", "price"]


async def test_llm_mode_sends_the_whole_schema_and_no_known_fields():
    p = Fake(ok(name="Mug", price=9.5, material="stoneware"))
    await extract_llm(html(), Mug, provider=p, mode="llm")
    assert p.calls[0].schema is Mug and "<known_fields>" not in p.calls[0].user


async def test_cache_hit_makes_no_provider_call_and_is_served_when_budget_is_spent(tmp_path):
    cache = LLMCache(tmp_path / "c.db")
    p = Fake()
    first = await extract_llm(html(), Mug, provider=p, cache=cache)
    spent = LLMBudget(max_requests=1)
    spent.record(LLMUsage(requests=1, cost_usd=0.0))
    again = await extract_llm(html(), Mug, provider=p, cache=cache, budget=spent)
    assert len(p.calls) == 1 and again.cached and again.usage.requests == 0 and again.data == first.data
    with pytest.raises(LLMBudgetError):
        await extract_llm(html(1), Mug, provider=p, cache=cache, budget=spent)


async def test_fallback_answer_is_cached_under_the_requested_model():
    def fallback(schema):
        c = ok(material="stoneware")(schema)
        return c.model_copy(update={"model": "fallback-x"})

    cache = LLMCache(":memory:")
    p = Fake(fallback)
    r = await extract_llm(html(), Mug, provider=p, cache=cache)
    assert r.model == "fallback-x" and r.requested_model == "fake-1" and any("fallback" in w for w in r.warnings)
    assert (await extract_llm(html(), Mug, provider=p, cache=cache)).cached


async def test_corrupt_cache_entry_is_dropped_and_failures_are_not_cached():
    cache = LLMCache(":memory:")
    p = Fake(ok(material="stoneware"))
    await extract_llm(html(), Mug, provider=p, cache=cache)
    key = cache._db.execute("SELECT key FROM llm_results").fetchone()[0]
    cache.put(key, '{"wrong": 1}', "m", LLMUsage())
    r = await extract_llm(html(), Mug, provider=p, cache=cache)
    assert not r.cached and len(p.calls) == 2
    cache.clear()
    with pytest.raises(LLMRefusalError):
        await extract_llm(html(), Mug, provider=Fake(refuse()), cache=cache)
    assert len(cache) == 0


async def test_cookies_and_headers_are_never_sent():
    p = Fake()
    fetch = FetchResult(url="https://s.com/p", status_code=200, html=html(), cookies={"sid": "SECRET_C"},
                        headers={"Authorization": "SECRET_H"})
    await extract_llm(fetch, Mug, provider=p)
    sent = json.dumps([(c.system, c.user) for c in p.calls])
    assert "SECRET" not in sent


async def test_scrape_result_source_skips_scraping(monkeypatch):
    page = build_scrape_result(FetchResult(url="https://s.com/p", status_code=200, html=html()))
    monkeypatch.setattr("omniscrape.client.build_scrape_result", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    r = await extract_llm(page, Mug, provider=Fake())
    assert r.data.material == "stoneware"


class FakeClient:
    def __init__(self, status=200, body=None):
        self.fetched, self.closed, self.status, self.body = [], 0, status, body or html()

    async def fetch(self, url):
        self.fetched.append(url)
        return FetchResult(url=url, status_code=self.status, html=self.body)

    async def close(self):
        self.closed += 1


async def test_url_source_uses_the_client_and_closes_only_what_it_created(monkeypatch):
    mine = FakeClient()
    await extract_llm("https://s.com/p", Mug, provider=Fake(), client=mine)
    assert mine.fetched == ["https://s.com/p"] and mine.closed == 0
    made = FakeClient()
    monkeypatch.setattr(pipe, "_new_client", lambda: made)
    await extract_llm("https://s.com/p", Mug, provider=Fake())
    assert made.fetched and made.closed == 1


@pytest.mark.parametrize("status,exc", [(404, ServerError), (403, BlockedError)])
async def test_error_pages_are_never_sent_to_the_model(status, exc):
    p = Fake()
    with pytest.raises(exc):
        await extract_llm("https://s.com/p", Mug, provider=p, client=FakeClient(status=status, body="<html>no</html>"))
    assert p.calls == []


async def test_bad_sources_and_arguments():
    for src in ("ftp://x/y", "hello", "file:///etc/passwd", 5):
        with pytest.raises(ConfigError):
            await extract_llm(src, Mug, provider=Fake())
    with pytest.raises(ConfigError):
        await extract_llm(html(), Mug, provider=Fake(), mode="nope")
    with pytest.raises(ConfigError):
        await extract_llm(html(), dict, provider=Fake())


async def test_many_stops_at_the_budget_and_keeps_paid_results():
    p = Fake()
    pages = [html(i, f"body {i}") for i in range(5)]
    out = await extract_llm_many(pages, Mug, provider=p, budget=LLMBudget(max_tokens=25_000), concurrency=1)
    assert [isinstance(o, LLMBudgetError) for o in out] == [False] * 3 + [True] * 2 and len(p.calls) == 3
    assert all(o.data.name == "Mug" for o in out[:3])


async def test_many_with_shared_budget_does_not_overshoot_beyond_inflight_calls():
    p = Fake()
    p.gate = asyncio.Event()
    b = LLMBudget(max_tokens=25_000)
    pages = [html(i, f"body {i}") for i in range(12)]
    out = await extract_llm_many(pages, Mug, provider=p, budget=b, concurrency=4)
    assert p.peak <= 4 and b.usage.total_tokens <= 25_000 + 4 * 10_000
    assert any(isinstance(o, LLMBudgetError) for o in out) and len(out) == 12
    assert all(o.data.name == "Mug" for o in out if not isinstance(o, Exception))


async def test_many_per_domain_throttle_limits_concurrent_fetches():
    state = {"now": 0, "peak": 0}

    class Slow(FakeClient):
        async def fetch(self, url):
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
            await asyncio.sleep(0.01)
            state["now"] -= 1
            return await super().fetch(url)

    urls = [f"https://same.com/{i}" for i in range(6)]
    await extract_llm_many(urls, Mug, provider=Fake(), client=Slow(), concurrency=6, per_domain_concurrency=1)
    assert state["peak"] == 1


async def test_many_closes_an_owned_provider_once(monkeypatch):
    p = Fake()
    monkeypatch.setattr(pipe, "_default_provider", lambda: p)
    await extract_llm_many([html(0), html(1)], Mug)
    assert p.closed == 1
    await extract_llm(html(), Mug, provider=p)
    assert p.closed == 1        # a provider you pass in is yours to close


def test_sync_wrapper_closes_on_the_same_loop_and_is_repeatable():
    p = Fake()
    loops = []
    r = extract_llm_sync(html(), Mug, provider=p)
    assert r.data.material == "stoneware" and p.closed == 1
    loops.append(p.calls[0].loop)
    extract_llm_sync(html(), Mug, provider=p)
    assert p.closed == 2 and p.calls[1].loop is not loops[0]


async def test_nothing_is_printed_and_the_result_serialises(capsys):
    r = await extract_llm(html(), Mug, provider=Fake())
    json.dumps(r.to_extraction().model_dump(mode="json"))
    assert capsys.readouterr().out == ""


async def test_plain_schema_without_rules_sends_the_whole_schema():
    p = Fake(ok(title="T", summary="S"))
    r = await extract_llm("<html><body><p>hello</p></body></html>", Plain, provider=p)
    assert p.calls[0].schema is Plain and r.fields_from_rules == [] and r.fields_from_llm == ["title", "summary"]


async def test_known_value_rejected_by_a_class_validator_goes_to_the_model_without_a_wasted_call():
    class V(BaseModel):
        name: str
        price: float
        material: str

        @field_validator("price")
        @classmethod
        def pricey(cls, v: float) -> float:
            if v < 10:
                raise ValueError("price must be >= 10")
            return v

    p = Fake(ok(price=12.0, material="stoneware"))
    r = await extract_llm(html(), V, provider=p)
    assert len(p.calls) == 1 and "price" in r.fields_from_llm and set(p.calls[0].schema.model_fields) == {"price", "material"}


async def test_cache_errors_never_lose_a_paid_result():
    import sqlite3

    class Broken(LLMCache):
        def put(self, *a, **k):
            raise sqlite3.OperationalError("database is locked")

        def get(self, key):
            raise sqlite3.OperationalError("database is locked")

    b = LLMBudget()
    r = await extract_llm(html(), Mug, provider=Fake(), cache=Broken(":memory:"), budget=b)
    assert r.data.material == "stoneware" and any("cache unavailable" in w for w in r.warnings)
    assert b.usage.requests == 1


async def test_bad_concurrency_arguments_and_bom_html_and_sync_in_a_loop():
    with pytest.raises(ConfigError):
        await extract_llm_many([html()], Mug, provider=Fake(), per_domain_concurrency=0)
    r = await extract_llm("\ufeff" + html(), Mug, provider=Fake())
    assert r.data.name == "Mug"
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ConfigError, match="event loop"):
            extract_llm_sync(html(), Mug, provider=Fake())


def test_truncation_retry_limit_follows_the_provider():
    class P:
        max_output_tokens = 21_000

    assert pipe._bigger_max_tokens(P()) == 21_000          # no default known: go straight to the ceiling
    P.max_tokens = 16_000
    assert pipe._bigger_max_tokens(P()) == 21_000
    P.max_tokens = 4_000
    assert pipe._bigger_max_tokens(P()) == 8_000
    assert pipe._bigger_max_tokens(object()) is None


async def test_a_failing_owned_closer_does_not_hide_the_result(monkeypatch):
    class BadClose(Fake):
        async def aclose(self):
            raise RuntimeError("close failed")

    p = BadClose()
    monkeypatch.setattr(pipe, "_default_provider", lambda: p)
    r = await extract_llm(html(), Mug)
    assert r.data.name == "Mug"


async def test_estimate_llm_makes_no_provider_call_and_reports_the_plan():
    from omniscrape.llm import ModelPrice
    from omniscrape.llm.pipeline import estimate_llm

    p = Fake(RuntimeError("must not be called"))
    p.prices = {"fake-1": ModelPrice(input=4, output=20)}
    est = await estimate_llm(html(), Mug, provider=p)
    assert p.calls == [] and est["model_call_needed"] and est["fields_for_llm"] == ["material"]
    assert est["fields_from_rules"] == ["name", "price"] and est["est_input_tokens"] > 0
    assert est["max_output_tokens"] == 1000 and est["est_max_cost_usd"] > 0

    class Done(BaseModel):
        name: str

    est = await estimate_llm(html(), Done, provider=p)
    assert not est["model_call_needed"] and est["est_input_tokens"] == 0
    assert (await estimate_llm(html(), Mug))["est_max_cost_usd"] is None      # no provider at all: still works



async def test_result_model_is_empty_when_rules_filled_the_schema_and_no_model_ran():
    class Done(BaseModel):
        name: str

    r = await extract_llm(html(), Done, provider=Fake(RuntimeError("must not be called")))
    assert r.model == "" and r.requested_model == "fake-1" and r.usage.requests == 0
