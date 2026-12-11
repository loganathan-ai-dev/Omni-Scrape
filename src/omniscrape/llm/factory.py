"""Build a provider from a short string, for the CLI and MCP server.

``claude`` / ``claude:MODEL`` / ``claude-MODEL`` -> ``ClaudeProvider``; ``litellm:MODEL`` -> ``LiteLLMProvider``.
Nothing else is guessed: an unprefixed non-Claude model id is an error, so a typo never reaches LiteLLM by
accident. API keys are never arguments here (and are never logged): the SDKs read ``ANTHROPIC_API_KEY``,
``OPENAI_API_KEY`` and so on from the environment. ``OMNISCRAPE_LLM_MODEL`` supplies the default spec.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any, Optional

from omniscrape.exceptions import ConfigError

ENV_MODEL = "OMNISCRAPE_LLM_MODEL"

Factory = Callable[[str, dict[str, Any]], Any]


def _claude(model: str, opts: dict[str, Any]) -> Any:
    from omniscrape.llm.providers.claude import ClaudeProvider

    return ClaudeProvider(model, **opts) if model else ClaudeProvider(**opts)


def _litellm(model: str, opts: dict[str, Any]) -> Any:
    from omniscrape.llm.providers.litellm import LiteLLMProvider

    if not model:
        raise ConfigError('litellm needs a model, e.g. "litellm:openai/gpt-4o-mini"')
    opts = {k: v for k, v in opts.items() if k == "max_tokens"}      # effort is a Claude-only option
    return LiteLLMProvider(model, **opts)


# Scheme -> factory. Tests may register their own (for example a fake provider).
_FACTORIES: dict[str, Factory] = {"claude": _claude, "litellm": _litellm}


def make_provider(spec: Optional[str] = None, *, max_tokens: Optional[int] = None, effort: Optional[str] = None) -> Any:
    """Create a provider from ``spec`` (default: ``$OMNISCRAPE_LLM_MODEL``, else ``claude``)."""
    text = (spec or os.environ.get(ENV_MODEL) or "claude").strip()
    opts: dict[str, Any] = {}
    if max_tokens is not None:
        opts["max_tokens"] = max_tokens
    if effort is not None:
        opts["effort"] = effort
    if ":" in text:
        scheme, rest = text.split(":", 1)          # first colon only: "litellm:bedrock/x:0" keeps its ":0"
        factory = _FACTORIES.get(scheme)
        if factory is None:
            raise ConfigError(f"unknown provider {scheme!r} in {text!r}; use claude[:MODEL] or litellm:MODEL")
        return factory(rest, opts)
    if text == "claude":
        return _FACTORIES["claude"]("", opts)
    if text.startswith("claude-"):
        return _FACTORIES["claude"](text, opts)
    if text in _FACTORIES:
        return _FACTORIES[text]("", opts)
    raise ConfigError(f'unrecognised model {text!r}: use "claude", "claude:MODEL" or "litellm:MODEL"')
