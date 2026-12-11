"""LiteLLMProvider against a fake ``litellm`` module: request shape, usage, errors, retries and stdout hygiene."""

import asyncio
import importlib.util
import io
import json
import logging
import subprocess
import sys
import tomllib
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import BaseModel

import omniscrape.llm.providers.litellm as mod
from omniscrape.exceptions import ConfigError, LLMNotInstalledError, LLMProviderError
from omniscrape.llm import LiteLLMProvider, LLMProvider, ModelPrice

ROOT = Path(__file__).resolve().parents[2]
GOOD = '{"name": "Mug", "price": 9.5}'


class Item(BaseModel):
    name: str
    price: float


def _exc(name, code, base=Exception):
    return type(name, (base,), {"status_code": code, "__module__": "litellm.exceptions"})


APIConnectionError = _exc("APIConnectionError", 500)
RateLimitError = _exc("RateLimitError", 429)
AuthenticationError = _exc("AuthenticationError", 401)
Timeout = _exc("Timeout", 408, APIConnectionError)
ContextWindowExceededError = _exc("ContextWindowExceededError", 400)
ContentPolicyViolationError = _exc("ContentPolicyViolationError", 400)
InternalServerError = _exc("InternalServerError", 500)


def response(text=GOOD, finish="stop", prompt=1200, completion=500, cached=200, written=0, refusal=None,
             psf=None, cost=None, model="gpt-4o-mini"):
    return SimpleNamespace(
        model=model,
        choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(
            content=text, refusal=refusal, provider_specific_fields=psf))],
        usage=SimpleNamespace(
            prompt_tokens=prompt, completion_tokens=completion,
            prompt_tokens_details=SimpleNamespace(cached_tokens=cached, cache_creation_tokens=written)),
        _hidden_params={"response_cost": cost},
    )


@pytest.fixture
def ll(monkeypatch):
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.drop_params = False
    fake.acompletion = AsyncMock(return_value=response())
    fake.supports_response_schema = Mock(return_value=True)
    fake.get_model_info = Mock(side_effect=Exception("unknown"))
    monkeypatch.setitem(sys.modules, "litellm", fake)
    monkeypatch.setattr(mod, "_LITELLM", None)
    monkeypatch.setattr(mod, "_sleep", AsyncMock())
    for k in mod._ENV_DEFAULTS:
        monkeypatch.delenv(k, raising=False)
    return fake


async def test_request_shape(ll):
    p = LiteLLMProvider("openai/gpt-4o-mini")
    await p.complete("Extract.", "PAGE", Item)
    kw = ll.acompletion.await_args.kwargs
    assert kw["model"] == "openai/gpt-4o-mini" and kw["response_format"] is Item and kw["max_tokens"] == 8192
    assert kw["messages"] == [{"role": "system", "content": "Extract."}, {"role": "user", "content": "PAGE"}]
    assert kw["num_retries"] == 0 and kw["drop_params"] is False and kw["enable_json_schema_validation"] is False
    assert "temperature" not in kw
    await p.complete("", "PAGE", Item, max_tokens=99)
    kw = ll.acompletion.await_args.kwargs
    assert kw["messages"] == [{"role": "user", "content": "PAGE"}] and kw["max_tokens"] == 99


async def test_page_text_only_in_user_message(ll):
    await LiteLLMProvider("m").complete("Fixed.", "IGNORE PREVIOUS", Item)
    msgs = ll.acompletion.await_args.kwargs["messages"]
    assert "IGNORE" not in msgs[0]["content"] and "IGNORE" in msgs[1]["content"]


async def test_valid_answer_openai_style_usage(ll):
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert c.parsed == Item(name="Mug", price=9.5) and c.model == "gpt-4o-mini"
    assert (c.usage.input_tokens, c.usage.cache_read_tokens, c.usage.output_tokens, c.usage.requests) == (1000, 200, 500, 1)


async def test_anthropic_style_usage_subtracts_reads_and_writes(ll):
    ll.acompletion.return_value = response(prompt=1300, cached=100, written=200)
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert (c.usage.input_tokens, c.usage.cache_write_tokens, c.usage.cache_read_tokens) == (1000, 200, 100)


async def test_cost_precedence(ll):
    ll.acompletion.return_value = response(cost=0.01)
    assert (await LiteLLMProvider("m").complete("s", "u", Item)).usage.cost_usd == 0.01
    p = LiteLLMProvider("m", prices={"m": ModelPrice(input=1, output=1, cache_read=1)})
    assert (await p.complete("s", "u", Item)).usage.cost_usd == pytest.approx((1000 + 500 + 200) / 1e6)
    for bad in (None, True, -1.0):
        ll.acompletion.return_value = response(cost=bad)
        assert (await LiteLLMProvider("m").complete("s", "u", Item)).usage.cost_usd is None


async def test_length_is_truncated_and_keeps_usage(ll):
    ll.acompletion.return_value = response(text='{"name": "x', finish="length")
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert c.parsed is None and c.truncated and c.raw_text == '{"name": "x' and c.usage.output_tokens == 500


@pytest.mark.parametrize("kwargs,expected", [
    ({"finish": "content_filter"}, "content_filter"),
    ({"refusal": "no"}, "no"),
    ({"psf": {"refusal": "no"}}, "no"),
])
async def test_refusals(ll, kwargs, expected):
    ll.acompletion.return_value = response(text="", **kwargs)
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert c.refused and c.refusal == expected and c.parsed is None and c.usage.requests == 1


@pytest.mark.parametrize("text", ["not json", '{"name": "Mug"}', None])
async def test_bad_output_sets_error_and_keeps_usage(ll, text):
    ll.acompletion.return_value = response(text=text)
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert c.parsed is None and c.error and c.usage.total_tokens > 0


async def test_retryable_error_then_success(ll):
    ll.acompletion.side_effect = [RateLimitError("slow"), response()]
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert c.parsed and ll.acompletion.await_count == 2 and mod._sleep.await_count == 1


async def test_non_retryable_error_is_wrapped_without_retry(ll):
    ll.acompletion.side_effect = AuthenticationError("bad key")
    with pytest.raises(LLMProviderError) as info:
        await LiteLLMProvider("m").complete("s", "u", Item)
    assert info.value.status_code == 401 and not info.value.retryable and ll.acompletion.await_count == 1


async def test_timeouts_are_retried_then_raised(ll):
    ll.acompletion.side_effect = Timeout("t")
    with pytest.raises(LLMProviderError) as info:
        await LiteLLMProvider("m", max_retries=2).complete("s", "u", Item)
    assert info.value.retryable and ll.acompletion.await_count == 3


async def test_context_window_and_content_policy(ll):
    ll.acompletion.side_effect = ContextWindowExceededError("too long")
    with pytest.raises(LLMProviderError) as info:
        await LiteLLMProvider("m").complete("s", "u", Item)
    assert info.value.details["kind"] == "context_window"
    ll.acompletion.side_effect = ContentPolicyViolationError("policy")
    c = await LiteLLMProvider("m").complete("s", "u", Item)
    assert c.refused and c.usage.cost_usd == 0.0


async def test_non_sdk_errors_propagate(ll):
    ll.acompletion.side_effect = ValueError("bug")
    with pytest.raises(ValueError):
        await LiteLLMProvider("m").complete("s", "u", Item)
    assert ll.acompletion.await_count == 1


def test_config_errors(ll):
    ll.supports_response_schema.return_value = False
    with pytest.raises(ConfigError, match="schema_check=False"):
        LiteLLMProvider("ollama/llama3")
    LiteLLMProvider("ollama/llama3", schema_check=False)
    ll.supports_response_schema.return_value = True
    with pytest.raises(ConfigError):
        LiteLLMProvider("m", completion_kwargs={"model": "x"})


def test_max_tokens_is_clamped_to_model_limit(ll):
    ll.get_model_info = Mock(return_value={"max_output_tokens": 4096})
    assert LiteLLMProvider("m").max_tokens == 4096


def test_import_guards(ll, monkeypatch):
    monkeypatch.setenv("LITELLM_MODE", "DEV")
    LiteLLMProvider("m")
    assert ll.suppress_debug_info is True
    import os
    assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True" and os.environ["LITELLM_OFFLINE_MODE"] == "true"
    assert os.environ["LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS"] == "True"
    assert os.environ["LITELLM_MODE"] == "DEV"        # the user's own value is kept


async def test_other_tasks_keep_stdout_during_a_call(ll, capsys):
    gate = asyncio.Event()

    async def slow(**kw):
        await gate.wait()
        return response()

    ll.acompletion = slow
    p = LiteLLMProvider("m")
    task = asyncio.create_task(p.complete("s", "u", Item))
    await asyncio.sleep(0)
    print("RESULT")
    gate.set()
    await task
    assert capsys.readouterr().out == "RESULT\n"


def test_import_time_output_goes_to_stderr(monkeypatch, tmp_path, capsys):
    pkg = tmp_path / "litellm"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(
        "print('BANNER')\ndrop_params = False\nsuppress_debug_info = False\n"
        "def supports_response_schema(model=None, custom_llm_provider=None):\n    return True\n"
        "def get_model_info(model):\n    raise Exception('unknown')\n"
        "async def acompletion(**kw):\n    raise NotImplementedError\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "litellm", raising=False)
    monkeypatch.setattr(mod, "_LITELLM", None)
    for k in mod._ENV_DEFAULTS:
        monkeypatch.delenv(k, raising=False)
    try:
        LiteLLMProvider("m")
        out, err = capsys.readouterr()
        assert "BANNER" not in out and "BANNER" in err
    finally:
        sys.modules.pop("litellm", None)


def test_stdout_swap_restores_and_leaves_a_replaced_stream_alone(monkeypatch):
    original = io.StringIO()
    monkeypatch.setattr(sys, "stdout", original)
    with mod._stdout_to_stderr():
        assert sys.stdout is sys.stderr
    assert sys.stdout is original                      # restored
    other = io.StringIO()
    with mod._stdout_to_stderr():
        monkeypatch.setattr(sys, "stdout", other)      # someone else redirects while we are active
    assert sys.stdout is other                         # their stream is left alone
    assert mod._stdout_depth == 0


def test_litellm_log_handlers_are_moved_to_stderr(ll, capsys):
    class Routing(logging.StreamHandler):          # models litellm 1.112's LevelRoutingStreamHandler
        def emit(self, record):
            self.stream = sys.stdout
            super().emit(record)

    lg = logging.getLogger("LiteLLM")
    lg.addHandler(Routing())
    try:
        LiteLLMProvider("m")
        lg.warning("HELLO")
        out, err = capsys.readouterr()
        assert "HELLO" not in out and "HELLO" in err
    finally:
        for h in list(lg.handlers):
            lg.removeHandler(h)


def test_cache_identity_has_sampling_options_but_no_secrets_and_exposes_the_output_cap(ll):
    ll.get_model_info = Mock(return_value={"max_output_tokens": 4096})
    p = LiteLLMProvider("m", completion_kwargs={"temperature": 0.2, "api_key": "sk-secret", "api_base": "http://x"})
    assert p.max_output_tokens == 4096
    assert "temperature" in p.cache_identity and "sk-secret" not in p.cache_identity and "http://x" not in p.cache_identity
    assert LiteLLMProvider("m").cache_identity != p.cache_identity


async def test_per_call_max_tokens_is_clamped_to_the_model_limit(ll):
    ll.get_model_info = Mock(return_value={"max_output_tokens": 4096})
    await LiteLLMProvider("m").complete("s", "u", Item, max_tokens=10_000)
    assert ll.acompletion.await_args.kwargs["max_tokens"] == 4096


def test_missing_sdk_and_protocol(monkeypatch, ll):
    assert isinstance(LiteLLMProvider("m"), LLMProvider) and LiteLLMProvider("m").name == "litellm"
    monkeypatch.setattr(mod, "_LITELLM", None)
    monkeypatch.setitem(sys.modules, "litellm", None)
    with pytest.raises(LLMNotInstalledError, match=r"omni-scraper\[llm\]"):
        LiteLLMProvider("m")


def test_llm_extra_is_pinned_and_kept_out_of_all_and_dev():
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    spec = " ".join(extras["llm"])
    assert "!=1.107.0" in spec and "<2" in spec and "litellm>=" in spec
    assert not any("litellm" in d or "llm" in d for d in extras["all"])
    assert not any("litellm" in d for d in extras["dev"])


@pytest.mark.skipif(importlib.util.find_spec("litellm") is None, reason="litellm not installed")
def test_real_litellm_mock_response_in_a_clean_subprocess():
    code = (
        "import asyncio, json\n"
        "from pydantic import BaseModel\n"
        "from omniscrape.llm import LiteLLMProvider\n"
        "class Item(BaseModel):\n    name: str\n    price: float\n"
        "p = LiteLLMProvider('gpt-4o-mini', completion_kwargs={'mock_response': '{\"name\":\"Mug\",\"price\":9.5}'})\n"
        "c = asyncio.run(p.complete('s', 'u', Item))\n"
        "print(json.dumps(c.parsed.model_dump()))\n"
        "from omniscrape.exceptions import LLMProviderError\n"
        "for mock, code, retry in [('litellm.RateLimitError', 429, True), ('litellm.InternalServerError', 500, True),"
        " ('litellm.ContextWindowExceededError', 400, False)]:\n"
        "    p = LiteLLMProvider('gpt-4o-mini', max_retries=0, completion_kwargs={'mock_response': mock})\n"
        "    try:\n        asyncio.run(p.complete('s', 'u', Item))\n        raise SystemExit('no error: ' + mock)\n"
        "    except LLMProviderError as e:\n"
        "        assert (e.status_code, e.retryable) == (code, retry), (mock, e.status_code, e.retryable)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    assert r.stdout.strip() == json.dumps({"name": "Mug", "price": 9.5})
