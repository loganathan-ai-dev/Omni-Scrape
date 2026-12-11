"""LLM layer contract: usage arithmetic, Completion flags, the provider protocol and error taxonomy."""

import omniscrape
from omniscrape.exceptions import (
    LLMBudgetError,
    LLMError,
    LLMNotInstalledError,
    LLMOutputError,
    LLMRefusalError,
    OmniScrapeError,
)
from omniscrape.llm import Completion, LLMProvider, LLMUsage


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

        async def complete(self, system, user, schema, max_tokens=4096):
            return Completion(model=self.model)

    assert isinstance(Fake(), LLMProvider)
    assert not isinstance(object(), LLMProvider)


def test_llm_errors_share_one_base_and_not_installed_is_importerror():
    for cls in (LLMNotInstalledError, LLMRefusalError, LLMOutputError, LLMBudgetError):
        assert issubclass(cls, LLMError) and issubclass(cls, OmniScrapeError)
    assert issubclass(LLMNotInstalledError, ImportError)


def test_importing_omniscrape_does_not_load_llm_sdks():
    import sys

    assert omniscrape.__version__
    assert "anthropic" not in sys.modules and "litellm" not in sys.modules
