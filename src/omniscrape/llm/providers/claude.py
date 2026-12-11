"""Native Claude backend on the official ``anthropic`` SDK (install ``omni-scraper[claude]``).

Structured output uses ``output_config.format`` (a JSON Schema) and is validated locally, not with
``messages.parse``: ``parse`` raises on a truncated or invalid answer and the billed usage would be lost.
Page content is sent to Anthropic; it is only ever placed in the user turn.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal, Optional, TypeVar, Union

from pydantic import BaseModel, ValidationError

from omniscrape.exceptions import ConfigError, LLMNotInstalledError, LLMProviderError
from omniscrape.llm.models import Completion, LLMUsage, ModelPrice
from omniscrape.observability.logging import get_logger

S = TypeVar("S", bound=BaseModel)

logger = get_logger("omniscrape.llm.claude")

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_TOKENS = 16_000
# The SDK refuses non-streaming requests above ~21,333 output tokens (it would exceed its timeout).
MAX_NONSTREAMING_TOKENS = 21_000
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD per million tokens (list prices, checked 2026-12). Override with ``ClaudeProvider(prices=...)``.
DEFAULT_PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": ModelPrice(input=4.0, output=20.0, cache_read=0.20, cache_write=5.0),
    "claude-opus-5": ModelPrice(input=5.0, output=25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-8": ModelPrice(input=5.0, output=25.0, cache_read=0.50, cache_write=6.25),
    "claude-sonnet-5-5": ModelPrice(input=2.0, output=10.0, cache_read=0.10, cache_write=2.50),
    "claude-sonnet-5": ModelPrice(input=2.0, output=10.0, cache_read=0.20, cache_write=2.50),
    "claude-fable-5-2": ModelPrice(input=8.0, output=40.0, cache_read=0.20, cache_write=10.0),
    # Models a "default" server-side fallback may route to. Cache prices are derived (0.1x read, 1.25x write).
    "claude-fable-5-1": ModelPrice(input=10.0, output=50.0, cache_read=1.0, cache_write=12.5),
    "claude-opus-4-7": ModelPrice(input=5.0, output=25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-6": ModelPrice(input=5.0, output=25.0, cache_read=0.50, cache_write=6.25),
    "claude-sonnet-4-6": ModelPrice(input=3.0, output=15.0, cache_read=0.30, cache_write=3.75),
    # Haiku 5.5: $0.10 / $0.50 per MTok for prompts up to 100K tokens (cache prices derived: 0.1x read, 1.25x
    # write). Longer prompts cost more, so those calls are left unpriced instead of mispriced.
    "claude-haiku-5-5": ModelPrice(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125,
                                   max_prompt_tokens=100_000),
}

Effort = Literal["low", "medium", "high", "xhigh", "max"]


def _import_sdk() -> Any:
    try:
        import anthropic
    except ImportError as e:
        raise LLMNotInstalledError(
            'Claude support needs the anthropic SDK: pip install "omni-scraper[claude]"', {"extra": "claude"}
        ) from e
    return anthropic


class ClaudeProvider:
    """``LLMProvider`` for the Claude API.

    Server-side refusal fallbacks are on by default (``fallbacks="default"``). They work on the Claude API
    and on Claude Models on Google Cloud (Anthropic managed), not on Bedrock, Vertex or Foundry: for those
    pass your own ``client=`` and ``fallbacks=None``. Pass ``fallbacks=["model-id", ...]`` to choose them.
    """

    name = "claude"
    max_output_tokens = MAX_NONSTREAMING_TOKENS   # ceiling the pipeline may raise max_tokens to on truncation

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        effort: Optional[Effort] = "low",
        max_tokens: int = DEFAULT_MAX_TOKENS,
        fallbacks: Union[Literal["default"], Sequence[str], None] = "default",
        prices: Optional[Mapping[str, ModelPrice]] = None,
        client: Any = None,
        api_key: Optional[str] = None,
        max_retries: int = 2,
        timeout: Optional[float] = None,
    ):
        self._sdk = _import_sdk()
        if max_tokens > MAX_NONSTREAMING_TOKENS:
            raise ConfigError(f"max_tokens above {MAX_NONSTREAMING_TOKENS} needs streaming, which is not supported")
        if fallbacks is not None and fallbacks != "default" and len(fallbacks) == 0:
            raise ConfigError('fallbacks must be "default", a non-empty list of model ids, or None')
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.fallbacks = fallbacks
        self.prices: dict[str, ModelPrice] = {**DEFAULT_PRICES, **(prices or {})}
        self._client = client
        self._owns_client = client is None
        self._api_key = api_key
        self._max_retries = max_retries
        self._timeout = timeout

    @property
    def cache_identity(self) -> str:
        """Everything about this provider that changes the answer; part of the result-cache key."""
        fb = self.fallbacks if isinstance(self.fallbacks, (str, type(None))) else ",".join(self.fallbacks)
        return f"claude:{self.model}:effort={self.effort}:fallbacks={fb}"

    # -- lifecycle ---------------------------------------------------------------------------------
    def _get_client(self) -> Any:
        if self._client is None:
            kw: dict[str, Any] = {"max_retries": self._max_retries}
            if self._api_key is not None:
                kw["api_key"] = self._api_key
            if self._timeout is not None:
                kw["timeout"] = self._timeout
            self._client = self._sdk.AsyncAnthropic(**kw)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.close()
            self._client = None

    async def __aenter__(self) -> ClaudeProvider:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # -- request -----------------------------------------------------------------------------------
    def _build_request(self, system: str, user: str, schema: type[S], max_tokens: Optional[int]) -> dict[str, Any]:
        mt = max_tokens or self.max_tokens
        if mt > MAX_NONSTREAMING_TOKENS:
            raise ConfigError(f"max_tokens above {MAX_NONSTREAMING_TOKENS} needs streaming, which is not supported")
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": self._sdk.transform_schema(schema)},
        }
        if self.effort:
            output_config["effort"] = self.effort
        # No `thinking`, `temperature` or top-level `cache_control`: Opus 5.5 rejects disabled thinking and
        # sampling parameters, and top-level auto-caching would land on the per-page user content.
        kw: dict[str, Any] = {
            "model": self.model,
            "max_tokens": mt,
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
        }
        if system:
            kw["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        if self.fallbacks is not None:
            kw["betas"] = [FALLBACK_BETA]
            kw["fallbacks"] = "default" if self.fallbacks == "default" else [{"model": m} for m in self.fallbacks]
        return kw

    # -- response ----------------------------------------------------------------------------------
    def _usage(self, response: Any) -> LLMUsage:
        """Sum per-attempt usage: with fallbacks the top-level usage covers only the final attempt."""
        u = response.usage
        iterations = getattr(u, "iterations", None)
        attempts: list[tuple[str, Any]] = []
        if iterations:
            for it in iterations:
                if getattr(it, "type", None) in ("message", "fallback_message"):
                    attempts.append((getattr(it, "model", None) or self.model, it))
        if not attempts:
            attempts = [(response.model or self.model, u)]
        total = LLMUsage()
        for model, a in attempts:
            piece = LLMUsage(
                input_tokens=getattr(a, "input_tokens", 0) or 0,
                output_tokens=getattr(a, "output_tokens", 0) or 0,
                cache_read_tokens=getattr(a, "cache_read_input_tokens", 0) or 0,
                cache_write_tokens=getattr(a, "cache_creation_input_tokens", 0) or 0,
                requests=0,
            )
            price = self.prices.get(model)
            piece.cost_usd = price.cost(piece) if price is not None and price.covers(piece) else None
            piece.requests = 1
            total = total + piece
        total.requests = 1   # one API call, even when the server tried several models
        return total

    @staticmethod
    def _text(response: Any) -> str:
        blocks = list(response.content or [])
        start = 0
        for i, b in enumerate(blocks):
            if b.type == "fallback":
                start = i + 1
        return "".join(b.text for b in blocks[start:] if b.type == "text")

    async def complete(
        self,
        system: str,
        user: str,
        schema: type[S],
        max_tokens: Optional[int] = None,
    ) -> Completion[S]:
        kw = self._build_request(system, user, schema, max_tokens)
        sdk = self._sdk
        try:
            response = await self._get_client().beta.messages.create(**kw)
        except sdk.APIStatusError as e:
            code = int(e.status_code)
            raise LLMProviderError(
                f"Claude API error {code}: {e}", retryable=code in (408, 409, 429) or code >= 500, status_code=code
            ) from e
        except sdk.APIConnectionError as e:
            raise LLMProviderError(f"Claude API connection error: {e}", retryable=True) from e
        except ValueError as e:
            # e.g. "Streaming is required for operations that may take longer than 10 minutes" on old models
            if "treaming" not in str(e):
                raise
            raise LLMProviderError(f"Claude client refused the request: {e}", retryable=False) from e
        except sdk.AnthropicError as e:  # CredentialsError, APIResponseValidationError, ...
            raise LLMProviderError(f"Claude client error: {e}", retryable=False) from e
        except TypeError as e:
            # With no credentials the SDK raises a bare TypeError at request time.
            if "authentication method" not in str(e):
                raise
            raise LLMProviderError(
                "No Anthropic credentials: set ANTHROPIC_API_KEY, run `ant auth login`, or pass api_key=",
                retryable=False,
            ) from e

        usage = self._usage(response)
        stop = str(response.stop_reason or "")
        answered_by = response.model or self.model
        iterations = getattr(response.usage, "iterations", None) or []
        if any(getattr(it, "type", None) == "fallback_message" for it in iterations):
            logger.info(
                "claude fallback served the call", extra={"extra": {"requested": self.model, "answered_by": answered_by}}
            )
        logger.debug(
            "claude call", extra={"extra": {"model": answered_by, "stop_reason": stop, "tokens": usage.total_tokens}}
        )
        base: dict[str, Any] = {"usage": usage, "stop_reason": stop, "model": answered_by}

        if stop == "refusal":
            details = getattr(response, "stop_details", None)
            reason = getattr(details, "explanation", None) or getattr(details, "category", None) or "refusal"
            return Completion[S](refusal=str(reason), **base)

        text = self._text(response)
        if stop in ("max_tokens", "model_context_window_exceeded"):
            return Completion[S](raw_text=text, **base)
        try:
            parsed = schema.model_validate_json(text)
        except ValidationError as e:
            return Completion[S](raw_text=text, error=str(e), **base)
        return Completion[S](parsed=parsed, raw_text=text, **base)
