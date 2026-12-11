import pytest

from omniscrape.exceptions import ConfigError
from omniscrape.llm import factory
from omniscrape.llm.factory import make_provider


@pytest.fixture
def seen(monkeypatch):
    calls = []

    def fake(model, opts):
        calls.append((model, opts))
        return ("fake", model, opts)

    for scheme in ("claude", "litellm"):
        monkeypatch.setitem(factory._FACTORIES, scheme, fake)
    monkeypatch.delenv("OMNISCRAPE_LLM_MODEL", raising=False)
    return calls


@pytest.mark.parametrize("spec,model", [
    ("claude", ""), ("claude:claude-opus-4-8", "claude-opus-4-8"), ("claude-opus-5-5", "claude-opus-5-5"),
])
def test_claude_specs(seen, spec, model):
    assert make_provider(spec)[1] == model


def test_litellm_spec_splits_on_the_first_colon_only(seen):
    assert make_provider("litellm:bedrock/anthropic.claude-3:0")[1] == "bedrock/anthropic.claude-3:0"


def test_options_are_passed_only_when_given(seen):
    make_provider("claude")
    make_provider("claude", max_tokens=500, effort="high")
    assert seen[0][1] == {} and seen[1][1] == {"max_tokens": 500, "effort": "high"}


def test_default_comes_from_the_environment_then_claude(seen, monkeypatch):
    assert make_provider()[1] == ""
    monkeypatch.setenv("OMNISCRAPE_LLM_MODEL", "litellm:ollama/llama3")
    assert make_provider()[1] == "ollama/llama3"
    assert make_provider("claude:x")[1] == "x"        # an explicit spec wins


@pytest.mark.parametrize("spec", ["gpt-4o-mini", "openai:gpt-4o", "llama3", "mistral/large"])
def test_unrecognised_models_are_rejected_not_guessed(seen, spec):
    with pytest.raises(ConfigError):
        make_provider(spec)


def test_registered_test_factories_work(monkeypatch):
    monkeypatch.setitem(factory._FACTORIES, "fake", lambda model, opts: ("f", model))
    assert make_provider("fake") == ("f", "") and make_provider("fake:m") == ("f", "m")


def test_real_claude_provider_is_built_without_an_api_key(monkeypatch):
    pytest.importorskip("anthropic")
    monkeypatch.delenv("OMNISCRAPE_LLM_MODEL", raising=False)
    p = make_provider("claude:claude-opus-4-8", max_tokens=1234)
    assert p.model == "claude-opus-4-8" and p.max_tokens == 1234
