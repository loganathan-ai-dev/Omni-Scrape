"""LLM layer contract: usage arithmetic, Completion flags, the provider protocol and error taxonomy."""

import subprocess
import sys

import pytest

from omniscrape.exceptions import (
    LLMBudgetError,
    LLMError,
    LLMNotInstalledError,
    LLMOutputError,
    LLMProviderError,
    LLMRefusalError,
    OmniScrapeError,
)
from omniscrape.llm import ClaudeProvider, Completion, LLMProvider, LLMUsage, ModelPrice


def test_usage_adds_and_totals():
    a = LLMUsage(input_tokens=10, output_tokens=5, cache_read_tokens=3, requests=1)
    b = LLMUsage(input_tokens=1, output_tokens=2, cache_write_tokens=4, requests=1)
    c = a + b
    assert (c.input_tokens, c.output_tokens, c.cache_read_tokens, c.cache_write_tokens, c.requests) == (11, 7, 3, 4, 2)
    assert c.total_tokens == 25


def test_usage_cost_stays_unknown_until_priced():
    assert (LLMUsage() + LLMUsage()).cost_usd is None
    assert (LLMUsage(cost_usd=0.5) + LLMUsage()).cost_usd == 0.5
    assert (LLMUsage(cost_usd=0.5) + LLMUsage(cost_usd=0.25)).cost_usd == 0.75


def test_completion_truncation_flag():
    assert Completion(stop_reason="max_tokens").truncated
    assert Completion(stop_reason="length").truncated
    assert not Completion(stop_reason="end_turn").truncated


def test_provider_protocol_is_structural():
    class Fake:
        name = "fake"
        model = "fake-1"

        async def complete(self, system, user, schema, max_tokens=None):
            return Completion(model=self.model)

    assert isinstance(Fake(), LLMProvider)
    assert not isinstance(object(), LLMProvider)


def test_llm_errors_share_one_base_and_not_installed_is_importerror():
    for cls in (LLMNotInstalledError, LLMRefusalError, LLMOutputError, LLMBudgetError):
        assert issubclass(cls, LLMError) and issubclass(cls, OmniScrapeError)
    assert issubclass(LLMNotInstalledError, ImportError)


def test_importing_llm_package_does_not_load_sdks():
    # A subprocess: pytest has already imported many modules, so sys.modules here proves nothing.
    code = (
        "import sys, omniscrape, omniscrape.llm, omniscrape.llm.providers, omniscrape.llm.providers.claude, omniscrape.llm.providers.litellm;"
        "assert not {'anthropic', 'litellm'} & set(sys.modules), sorted({'anthropic', 'litellm'} & set(sys.modules))"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_usage_cost_unknown_when_any_call_is_unpriced():
    priced = LLMUsage(requests=1, cost_usd=0.5)
    unpriced = LLMUsage(requests=1)
    assert (priced + unpriced).cost_usd is None
    assert (priced + LLMUsage()).cost_usd == 0.5      # an empty LLMUsage is the identity
    assert (LLMUsage() + priced).cost_usd == 0.5


def test_unpriced_tokens_without_a_request_count_still_make_cost_unknown():
    assert (LLMUsage(input_tokens=5) + LLMUsage(requests=1, cost_usd=1.0)).cost_usd is None


def test_model_price_cost_per_million_tokens():
    price = ModelPrice(input=4, output=20, cache_read=0.2, cache_write=5)
    usage = LLMUsage(input_tokens=1000, output_tokens=500, cache_read_tokens=2000, cache_write_tokens=100)
    assert abs(price.cost(usage) - (4000 + 10000 + 400 + 500) / 1e6) < 1e-12


def test_completion_refused_and_truncated_flags():
    assert Completion(refusal="cyber").refused
    assert Completion(stop_reason="refusal").refused
    assert Completion(stop_reason="content_filter").refused
    assert not Completion(stop_reason="end_turn").refused
    assert Completion(stop_reason="model_context_window_exceeded").truncated


def test_provider_error_carries_retry_info():
    err = LLMProviderError("boom", retryable=True, status_code=429)
    assert isinstance(err, LLMError) and err.retryable and err.status_code == 429
    assert not LLMProviderError("x").retryable


def test_claude_missing_sdk_raises_helpful_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(LLMNotInstalledError, match=r"omni-scraper\[claude\]"):
        ClaudeProvider()


def test_price_with_a_prompt_limit_does_not_apply_above_it():
    price = ModelPrice(input=1, output=1, max_prompt_tokens=1000)
    assert price.covers(LLMUsage(input_tokens=900, cache_read_tokens=100))
    assert not price.covers(LLMUsage(input_tokens=900, cache_read_tokens=101))
    assert ModelPrice(input=1, output=1).covers(LLMUsage(input_tokens=10**9))
