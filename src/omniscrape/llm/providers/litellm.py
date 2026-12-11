"""LiteLLM backend: many providers behind one adapter (install ``omni-scraper[llm]``).

LiteLLM was compromised on PyPI in 2026 (1.82.7, 1.82.8, 1.107.0), so the extra is pinned to a verified
floor and is not part of ``all``. Importing *this* module never imports litellm; the first
``LiteLLMProvider(...)`` does, after setting environment guards (no network fetch, no ``.env`` loading), with
litellm's import-time output and log handlers routed to stderr. ``litellm.set_verbose``,
``litellm._turn_on_debug()`` and ``LITELLM_PRINT_STANDARD_LOGGING_PAYLOAD`` print to stdout: never enable them
together with the CLI or MCP stdio. Page content is sent to the provider you choose and is only ever placed
in the user turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import sys
import threading
from collections.abc import Iterator, Mapping
from typing import Any, Optional, TypeVar

from pydantic import BaseModel, ValidationError

from omniscrape.exceptions import ConfigError, LLMNotInstalledError, LLMProviderError
from omniscrape.llm.models import Completion, LLMUsage, ModelPrice
from omniscrape.observability.logging import get_logger

S = TypeVar("S", bound=BaseModel)

logger = get_logger("omniscrape.llm.litellm")

DEFAULT_MAX_TOKENS = 8192

# Set (never overriding the user's own values) before litellm is imported.
_ENV_DEFAULTS = {
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",          # no price-map download on import
    "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS": "True",  # no beta-headers download on the first Anthropic call
    "LITELLM_OFFLINE_MODE": "true",
    "LITELLM_MODE": "PRODUCTION",                    # DEV mode runs load_dotenv() on import
}
_RESERVED = {
    "model", "messages", "response_format", "max_tokens", "max_completion_tokens", "drop_params", "num_retries",
    "max_retries", "stream", "n", "enable_json_schema_validation", "timeout",
}
_SDK_ROOTS = {"litellm", "openai", "httpx", "aiohttp"}
_LITELLM_LOGGERS = ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy")

_sleep = asyncio.sleep   # module-level so tests can patch it

_LITELLM: Any = None
_load_lock = threading.Lock()
_stdout_lock = threading.Lock()
_stdout_depth = 0
_saved_stdout: Any = None
_installed: Any = None


@contextlib.contextmanager
def _stdout_to_stderr() -> Iterator[None]:
    """Point ``sys.stdout`` at stderr around *synchronous* litellm code only.

    Never hold it across an ``await``: it swaps the process-wide stream, so every other task's and thread's
    prints would go to stderr for the duration of the call.
    """
    global _stdout_depth, _saved_stdout, _installed
    with _stdout_lock:
        if _stdout_depth == 0:
            _saved_stdout, _installed = sys.stdout, sys.stderr
            sys.stdout = _installed
        _stdout_depth += 1
    try:
        yield
    finally:
        with _stdout_lock:
            _stdout_depth -= 1
            if _stdout_depth == 0:
                if sys.stdout is _installed:   # someone swapped it meanwhile: leave theirs alone
                    sys.stdout = _saved_stdout
                _saved_stdout = _installed = None


class _StderrHandler(logging.StreamHandler):
    """Always writes to the *current* ``sys.stderr`` (it may be replaced after this handler is created)."""

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stderr
        super().emit(record)


def _route_litellm_logs_to_stderr() -> None:
    """litellm 1.112+ writes records below WARNING to stdout; move every stream handler to stderr."""
    for name in _LITELLM_LOGGERS:
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            if not isinstance(h, logging.StreamHandler) or isinstance(h, logging.FileHandler):
                continue
            if type(h) is _StderrHandler:
                continue
            new = _StderrHandler(sys.stderr)
            new.setLevel(h.level)
            new.setFormatter(h.formatter)
            for f in h.filters:
                new.addFilter(f)
            lg.removeHandler(h)
            lg.addHandler(new)
        if lg.level == logging.NOTSET:
            lg.setLevel(logging.WARNING)


def _load_litellm() -> Any:
    global _LITELLM
    with _load_lock:
        if _LITELLM is not None:
            return _LITELLM
        if "litellm" in sys.modules and sys.modules["litellm"] is not None:
            logger.debug("litellm was imported before OmniScrape; its import-time guards could not apply")
        for key, value in _ENV_DEFAULTS.items():
            os.environ.setdefault(key, value)
        try:
            with _stdout_to_stderr():
                import litellm
        except ImportError as e:
            raise LLMNotInstalledError(
                'LiteLLM support needs litellm: pip install "omni-scraper[llm]" (prefer the hash-pinned install '
                "described in the docs)",
                {"extra": "llm"},
            ) from e
        litellm.suppress_debug_info = True
        _route_litellm_logs_to_stderr()
        _LITELLM = litellm
        return litellm


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _classify(e: BaseException) -> Any:
    """``None`` for non-SDK errors (propagate), ``"refusal"``, or an ``LLMProviderError``."""
    mro = type(e).__mro__
    if not any(c.__module__.split(".")[0] in _SDK_ROOTS for c in mro):
        return None
    names = {c.__name__ for c in mro}
    if "ContentPolicyViolationError" in names:
        return "refusal"
    code = getattr(e, "status_code", None)
    code = code if isinstance(code, int) and not isinstance(code, bool) else None
    if "ContextWindowExceededError" in names:
        return LLMProviderError(
            f"LiteLLM error 400: context window exceeded: {e}", retryable=False, status_code=400,
            details={"kind": "context_window"},
        )
    retryable = "APIConnectionError" in names or code in (408, 409, 429) or (code is not None and code >= 500)
    return LLMProviderError(f"LiteLLM error {code}: {type(e).__name__}: {e}", retryable=retryable, status_code=code)


class LiteLLMProvider:
    """``LLMProvider`` for any model LiteLLM supports (``"openai/gpt-4o-mini"``, ``"ollama/llama3"``, ...).

    LiteLLM's own retries are disabled (``num_retries=0``) and replaced by ``max_retries`` with backoff here, so
    only retryable errors are retried. ``drop_params`` is off so unsupported parameters fail loudly; note that
    the ``LITELLM_DROP_PARAMS`` environment variable, if set, overrides it inside litellm.
    """

    name = "litellm"

    def __init__(
        self,
        model: str,
        *,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        prices: Optional[Mapping[str, ModelPrice]] = None,
        max_retries: int = 2,
        timeout: float = 600.0,
        drop_params: bool = False,
        schema_check: bool = True,
        completion_kwargs: Optional[Mapping[str, Any]] = None,
    ):
        self._ll = _load_litellm()
        extra = dict(completion_kwargs or {})
        clash = _RESERVED & extra.keys()
        if clash:
            raise ConfigError(f"completion_kwargs may not set {sorted(clash)}; use the constructor arguments")
        if getattr(self._ll, "drop_params", False) is True and not drop_params:
            logger.warning("litellm.drop_params is enabled globally (LITELLM_DROP_PARAMS); it overrides drop_params=False")
        if getattr(self._ll, "set_verbose", False) is True or os.environ.get("LITELLM_PRINT_STANDARD_LOGGING_PAYLOAD"):
            logger.warning(
                "litellm debug output goes to stdout; do not enable it together with the CLI or MCP stdio"
            )
        if schema_check:
            with _stdout_to_stderr():
                supported = self._ll.supports_response_schema(model=model)
            if not supported:
                raise ConfigError(
                    f"{model} does not support response_schema according to LiteLLM's local model map; "
                    "pass schema_check=False to send it anyway (the output is still validated locally)"
                )
        self._output_cap: Optional[int] = None
        try:
            with _stdout_to_stderr():
                cap = self._ll.get_model_info(model).get("max_output_tokens")
            if isinstance(cap, int) and cap > 0:
                self._output_cap = cap
                max_tokens = min(max_tokens, cap)
        except Exception:
            pass
        self.model = model
        self.max_tokens = max_tokens
        self.prices: dict[str, ModelPrice] = dict(prices or {})
        self.max_retries = max_retries
        self.timeout = timeout
        self.drop_params = drop_params
        self.completion_kwargs = extra

    @property
    def max_output_tokens(self) -> Optional[int]:
        """The model's output cap when LiteLLM knows it, else ``None``."""
        return self._output_cap

    @property
    def cache_identity(self) -> str:
        """Model plus the sampling options that change the answer; never secrets (api keys, base urls)."""
        sampling = {
            k: v for k, v in sorted(self.completion_kwargs.items())
            if k in {"temperature", "top_p", "top_k", "seed", "reasoning_effort", "thinking",
                     "frequency_penalty", "presence_penalty"}
        }
        return f"litellm:{self.model}:" + json.dumps(sampling, sort_keys=True, default=str)

    async def aclose(self) -> None:
        return None

    async def __aenter__(self) -> LiteLLMProvider:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # -- response ----------------------------------------------------------------------------------
    def _usage(self, resp: Any) -> LLMUsage:
        u = getattr(resp, "usage", None)
        details = getattr(u, "prompt_tokens_details", None)
        prompt = _int(getattr(u, "prompt_tokens", 0))
        read = _int(getattr(details, "cached_tokens", 0))
        write = _int(getattr(details, "cache_creation_tokens", 0)) or _int(getattr(u, "cache_creation_input_tokens", 0))
        usage = LLMUsage(
            input_tokens=max(0, prompt - read - write),   # litellm's prompt_tokens includes cached tokens
            output_tokens=_int(getattr(u, "completion_tokens", 0)),
            cache_read_tokens=read,
            cache_write_tokens=write,
            requests=1,
        )
        price = self.prices.get(self.model)
        if price is not None and price.covers(usage):
            usage.cost_usd = price.cost(usage)
        else:
            cost = (getattr(resp, "_hidden_params", None) or {}).get("response_cost")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
                usage.cost_usd = float(cost)
        return usage

    def _to_completion(self, resp: Any, schema: type[S]) -> Completion[S]:
        choice = resp.choices[0]
        msg = choice.message
        text = getattr(msg, "content", None) or ""
        finish = str(getattr(choice, "finish_reason", "") or "")
        refusal = getattr(msg, "refusal", None) or (getattr(msg, "provider_specific_fields", None) or {}).get("refusal")
        base: dict[str, Any] = {
            "usage": self._usage(resp),
            "stop_reason": finish,
            "model": getattr(resp, "model", None) or self.model,
        }
        if refusal or finish == "content_filter":
            return Completion[S](refusal=str(refusal or "content_filter"), raw_text=text, **base)
        if finish == "length":
            return Completion[S](raw_text=text, **base)
        if not text:
            return Completion[S](error="empty response", **base)
        try:
            parsed = schema.model_validate_json(text)
        except ValidationError as e:
            return Completion[S](raw_text=text, error=str(e), **base)
        return Completion[S](parsed=parsed, raw_text=text, **base)

    async def complete(
        self,
        system: str,
        user: str,
        schema: type[S],
        max_tokens: Optional[int] = None,
    ) -> Completion[S]:
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})
        mt = max_tokens or self.max_tokens
        if self._output_cap:
            mt = min(mt, self._output_cap)
        kw: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "response_format": schema,
            "max_tokens": mt,
            "drop_params": self.drop_params,
            "num_retries": 0,
            "enable_json_schema_validation": False,
            "timeout": self.timeout,
            **self.completion_kwargs,
        }
        attempt = 0
        while True:
            try:
                resp = await self._ll.acompletion(**kw)
                break
            except Exception as e:
                kind = _classify(e)
                if kind is None:
                    raise
                if kind == "refusal":
                    return Completion[S](
                        refusal=str(e)[:500] or "content_filter", stop_reason="content_filter",
                        usage=LLMUsage(requests=1, cost_usd=0.0), model=self.model,
                    )
                if not kind.retryable or attempt >= self.max_retries:
                    raise kind from e
                await _sleep(min(8.0, 0.5 * 2**attempt) + random.uniform(0, 0.25))
                attempt += 1
        return self._to_completion(resp, schema)
