"""``extract_llm``: fill a pydantic schema from a page, rules first and the model only for what is missing.

Flow per page: get a ``ScrapeResult`` (never cookies or headers) -> plan which fields the rule extractors
already know -> build a bounded prompt -> cache lookup -> one provider call (at most one retry) -> merge and
validate against the full user schema -> cache the successful answer. Page text is only ever sent in the
user turn (see ``input.py``).
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, TypeVar, Union
from urllib.parse import urlparse

from pydantic import BaseModel, RootModel, ValidationError

from omniscrape.exceptions import (
    BlockedError,
    ConfigError,
    LLMOutputError,
    LLMRefusalError,
    ServerError,
)
from omniscrape.llm.budget import LLMBudget
from omniscrape.llm.cache import LLMCache
from omniscrape.llm.input import (
    DEFAULT_MAX_INPUT_TOKENS,
    Mode,
    PromptInput,
    build_prompt,
    build_retry_user,
    estimate_tokens,
)
from omniscrape.llm.models import Completion, LLMResult, LLMUsage
from omniscrape.llm.rules import FieldPlan, known_for_prompt, partial_schema, plan_fields
from omniscrape.models import FetchResult, ScrapeResult
from omniscrape.observability.logging import get_logger

M = TypeVar("M", bound=BaseModel)
Source = Union[str, FetchResult, ScrapeResult]

logger = get_logger("omniscrape.llm.pipeline")

_DEFAULT_RETRY_MAX_TOKENS = 8192


def _default_provider() -> Any:
    from omniscrape.llm.providers.claude import ClaudeProvider

    return ClaudeProvider()


def _new_client() -> Any:
    from omniscrape.client import OmniClient

    return OmniClient()


@dataclass
class _Run:
    """Everything one ``extract_llm`` / ``extract_llm_many`` call shares between its pages."""

    schema: type[BaseModel]
    provider: Any
    budget: LLMBudget
    mode: str = "hybrid"
    cache: Optional[LLMCache] = None
    client: Any = None
    instructions: Optional[str] = None
    input_mode: Mode = "auto"
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS
    throttle: Any = None
    owned: list[Any] = field(default_factory=list)     # resources created here; closed in aclose()

    def get_client(self) -> Any:
        if self.client is None:
            self.client = _new_client()
            self.owned.append(self.client)
        return self.client

    async def aclose(self) -> None:
        for res in reversed(self.owned):
            closer = getattr(res, "aclose", None) or getattr(res, "close", None)
            if closer is None:
                continue
            try:
                out = closer()
                if asyncio.iscoroutine(out):
                    await out
            except Exception as e:      # one failing closer must not hide the others or the original error
                logger.warning("closing a resource failed", extra={"extra": {"error": str(e)}})


def _make_run(
    schema: type[BaseModel], *, provider: Any, mode: str, client: Any, cache: Any, budget: Optional[LLMBudget],
    instructions: Optional[str], input_mode: Mode, max_input_tokens: int,
) -> _Run:
    if not (isinstance(schema, type) and issubclass(schema, BaseModel)) or issubclass(schema, RootModel):
        raise ConfigError("schema must be a pydantic BaseModel subclass (not a RootModel)")
    if mode not in ("hybrid", "llm"):
        raise ConfigError('mode must be "hybrid" or "llm"')
    run = _Run(
        schema=schema, provider=provider, budget=budget or LLMBudget(), mode=mode, client=client,
        instructions=instructions, input_mode=input_mode, max_input_tokens=max_input_tokens,
    )
    try:
        if provider is None:
            run.provider = _default_provider()
            run.owned.append(run.provider)
        if cache is True or isinstance(cache, (str, Path)):
            run.cache = LLMCache(None if cache is True else cache)
            run.owned.append(run.cache)
        elif isinstance(cache, LLMCache):
            run.cache = cache
        elif cache not in (None, False):
            raise ConfigError("cache must be None, True, a path or an LLMCache")
    except BaseException:
        for res in run.owned:
            closer = getattr(res, "close", None)
            if callable(closer) and not asyncio.iscoroutinefunction(closer):
                closer()
        raise
    return run


# --------------------------------------------------------------------------------------------- source -> page
def _is_url(s: str) -> bool:
    parsed = urlparse(s)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc) and not any(c.isspace() for c in s)


def _check_fetch(fetch: FetchResult) -> None:
    from omniscrape.classifier.strategies import is_blocked

    if is_blocked(fetch):
        raise BlockedError(f"page is blocked ({fetch.status_code}); not sending it to a model", {"url": fetch.url})
    if fetch.status_code >= 400:
        raise ServerError(f"HTTP {fetch.status_code} for {fetch.url}", status_code=fetch.status_code)


_WARMED = False


def _warm_imports() -> None:
    """Import, once and on the calling thread, what ``build_scrape_result`` imports lazily.

    Several pages are scraped on worker threads at the same time; if two threads trigger those first imports
    together, Python can report an import deadlock.
    """
    global _WARMED
    if _WARMED:
        return
    import omniscrape.content.markdown  # noqa: F401
    import omniscrape.extract.entities  # noqa: F401
    import omniscrape.extract.product  # noqa: F401
    import omniscrape.parsers.selector  # noqa: F401
    import omniscrape.parsers.semantic  # noqa: F401

    _WARMED = True


async def _to_page(run: _Run, source: Source, url: Optional[str]) -> ScrapeResult:
    from omniscrape.client import build_scrape_result

    _warm_imports()

    if isinstance(source, ScrapeResult):
        if source.status_code >= 400:
            raise ServerError(f"HTTP {source.status_code} for {source.url}", status_code=source.status_code)
        return source
    if isinstance(source, FetchResult):
        fetch = source
    elif isinstance(source, str):
        text = source.lstrip("\ufeff").strip()
        if text.startswith("<"):
            fetch = FetchResult(url=url or "", status_code=200, html=source)
        elif _is_url(text):
            domain = urlparse(text).netloc
            if run.throttle is not None:
                await run.throttle.acquire(domain)
            try:
                fetch = await run.get_client().fetch(text)
            finally:
                if run.throttle is not None:
                    run.throttle.release(domain)
        else:
            raise ConfigError("source must be an http(s) URL, an HTML string, a FetchResult or a ScrapeResult")
    else:
        raise ConfigError("source must be an http(s) URL, an HTML string, a FetchResult or a ScrapeResult")
    _check_fetch(fetch)
    return await asyncio.to_thread(build_scrape_result, fetch, url)


# ------------------------------------------------------------------------------------------- calling the model
async def _call(
    budget: LLMBudget, provider: Any, system: str, user: str, call_schema: type[BaseModel],
    max_tokens: Optional[int], est: int,
) -> Completion[Any]:
    with budget.reserve(est) as res:
        completion = await provider.complete(system, user, call_schema, max_tokens=max_tokens)
        res.usage = completion.usage
    return completion


def _bigger_max_tokens(provider: Any) -> Optional[int]:
    """Output limit for a truncation retry: double the provider's default, within its hard ceiling."""
    cap = getattr(provider, "max_output_tokens", None)
    if not cap:
        return None
    current = getattr(provider, "max_tokens", None)
    return min(current * 2, cap) if current else cap


def _merge(
    run: _Run, call_schema: type[BaseModel], parsed: BaseModel, plan: FieldPlan
) -> BaseModel:
    if call_schema is run.schema:
        return parsed
    inputs: dict[str, Any] = {plan.key_of[n]: v for n, v in plan.known.items()}
    for n in type(parsed).model_fields:
        inputs[plan.key_of[n]] = getattr(parsed, n)
    return run.schema.model_validate(inputs)


Outcome = tuple[str, Any]     # ("ok", data) | ("refused", text) | ("context", None) | ("truncated", None) | ("invalid", msg)


def _judge(run: _Run, c: Completion[Any], call_schema: type[BaseModel], plan: FieldPlan) -> Outcome:
    if c.refused:
        return "refused", c.refusal or c.stop_reason or "refusal"
    if c.stop_reason == "model_context_window_exceeded":
        return "context", None
    if c.truncated:
        return "truncated", None
    if c.parsed is None:
        return "invalid", c.error or "no parsed output"
    try:
        return "ok", _merge(run, call_schema, c.parsed, plan)
    except ValidationError as e:
        return "invalid", str(e)


def _fail(message: str, c: Completion[Any], total: LLMUsage) -> LLMOutputError:
    return LLMOutputError(
        message,
        {"raw_text": c.raw_text[:2000], "error": c.error, "stop_reason": c.stop_reason, "usage": total.model_dump()},
    )


def _refusal(text: str, total: LLMUsage) -> LLMRefusalError:
    return LLMRefusalError(f"model refused to answer: {text}", {"usage": total.model_dump()})


# ------------------------------------------------------------------------------------------------ one page
@dataclass
class _Prepared:
    page: ScrapeResult
    plan: FieldPlan
    warnings: list[str]
    data: Optional[BaseModel] = None                 # set when rules alone filled the schema (no model call)
    call_schema: Optional[type[BaseModel]] = None
    prompt: Optional[PromptInput] = None


async def _prepare(run: _Run, source: Source, url: Optional[str]) -> _Prepared:
    """Everything before the model call: the page, the rules/model field split and the prompt."""
    schema = run.schema
    page = await _to_page(run, source, url)
    plan = plan_fields(page, schema, run.mode)
    warnings = list(plan.warnings)
    if not plan.missing:
        try:
            data = schema.model_validate({plan.key_of[n]: v for n, v in plan.known.items()})
            return _Prepared(page, plan, warnings, data=data)
        except ValidationError as e:
            warnings.append(f"rule-extracted values failed the schema ({e.error_count()} errors): asking the model")
            plan = FieldPlan(missing=list(schema.model_fields), key_of=plan.key_of, warnings=plan.warnings)
    call_schema = schema if not plan.known else partial_schema(schema, tuple(plan.missing))
    prompt: PromptInput = await asyncio.to_thread(
        build_prompt, page,
        fields=[plan.key_of[n] for n in plan.missing] if plan.known else (),
        known=known_for_prompt(plan, schema) or None,
        instructions=run.instructions, mode=run.input_mode, max_input_tokens=run.max_input_tokens,
    )
    if prompt.truncated:
        warnings.append(f"page content was truncated to fit max_input_tokens ({prompt.omitted_chars} characters omitted)")
    return _Prepared(page, plan, warnings, call_schema=call_schema, prompt=prompt)


async def _extract_one(run: _Run, source: Source, url: Optional[str]) -> LLMResult[Any]:
    schema, provider = run.schema, run.provider
    prep = await _prepare(run, source, url)
    page, plan, warnings = prep.page, prep.plan, prep.warnings
    base: dict[str, Any] = {
        "url": page.url, "provider": getattr(provider, "name", ""), "requested_model": getattr(provider, "model", ""),
    }
    if prep.data is not None:
        return LLMResult[schema](  # type: ignore[valid-type]
            data=prep.data, fields_from_rules=list(plan.known), model="", warnings=warnings, **base,
        )
    assert prep.call_schema is not None and prep.prompt is not None
    call_schema, prompt = prep.call_schema, prep.prompt
    meta: dict[str, Any] = {
        "input_truncated": prompt.truncated, "omitted_chars": prompt.omitted_chars, "input_mode": prompt.mode, **base,
    }

    key = run.cache.make_key(prompt, schema, provider) if run.cache is not None else None
    if run.cache is not None and key is not None:
        try:
            entry = run.cache.get(key)
        except sqlite3.Error as e:
            entry = None
            warnings.append(f"result cache unavailable: {e}")
        if entry is not None:
            try:
                parsed = call_schema.model_validate_json(entry.raw)
                data = _merge(run, call_schema, parsed, plan)
                return LLMResult[schema](  # type: ignore[valid-type]
                    data=data, fields_from_rules=list(plan.known), fields_from_llm=list(plan.missing),
                    model=entry.model, cached=True, warnings=warnings, **meta,
                )
            except ValidationError:
                try:
                    run.cache.delete(key)
                except sqlite3.Error as e:
                    warnings.append(f"result cache unavailable: {e}")

    c = await _call(run.budget, run.provider, prompt.system, prompt.user, call_schema, None, prompt.est_tokens)
    total = c.usage
    kind, payload = _judge(run, c, call_schema, plan)
    if kind in ("invalid", "truncated"):
        if kind == "invalid":
            user, max_tokens = build_retry_user(prompt, payload), None
            est = prompt.est_tokens + estimate_tokens(str(payload)[:2000])
        else:
            current = getattr(provider, "max_tokens", None) or _DEFAULT_RETRY_MAX_TOKENS
            bigger = _bigger_max_tokens(provider)
            if bigger is None or bigger <= current:
                raise _fail("model output was cut off and no larger output limit is available", c, total)
            user, max_tokens, est = prompt.user, bigger, prompt.est_tokens
        c = await _call(run.budget, run.provider, prompt.system, user, call_schema, max_tokens, est)
        total = total + c.usage
        kind, payload = _judge(run, c, call_schema, plan)
    if kind == "refused":
        raise _refusal(str(payload), total)
    if kind == "context":
        raise _fail("input exceeded the model's context window; lower max_input_tokens", c, total)
    if kind != "ok":
        raise _fail(f"model output did not match the schema: {payload or c.stop_reason}", c, total)

    if run.cache is not None and key is not None:
        raw = c.raw_text or (c.parsed.model_dump_json(by_alias=True) if c.parsed is not None else "")
        if raw:
            try:
                run.cache.put(key, raw, c.model, total)
            except sqlite3.Error as e:           # the answer is already paid for: never lose it to a cache error
                logger.warning("result cache write failed", extra={"extra": {"error": str(e)}})
                warnings.append(f"result cache unavailable: {e}")
    model = c.model or base["requested_model"]
    if model and base["requested_model"] and model != base["requested_model"]:
        warnings.append(f"answered by {model}, not the requested {base['requested_model']} (server-side fallback)")
    logger.info("llm extraction done", extra={"extra": {"url": page.url, "tokens": total.total_tokens}})
    return LLMResult[schema](  # type: ignore[valid-type]
        data=payload, fields_from_rules=list(plan.known), fields_from_llm=list(plan.missing),
        model=model, usage=total, warnings=warnings, **meta,
    )


# --------------------------------------------------------------------------------------------- public API
async def extract_llm(
    source: Source,
    schema: type[M],
    *,
    provider: Any = None,
    mode: Literal["hybrid", "llm"] = "hybrid",
    client: Any = None,
    cache: Union[None, bool, str, Path, LLMCache] = None,
    budget: Optional[LLMBudget] = None,
    url: Optional[str] = None,
    instructions: Optional[str] = None,
    input_mode: Mode = "auto",
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
) -> LLMResult[M]:
    """Fill ``schema`` from one page.

    ``source`` is an http(s) URL, an HTML string (pass ``url=`` for relative links), a ``FetchResult`` or a
    ``ScrapeResult``. In ``mode="hybrid"`` (default) fields the rule extractors already know are not sent to
    the model, and the model is skipped when rules fill the schema; ``mode="llm"`` always asks the model for
    every field. A provider, client or cache you pass in is never closed; ones created here are.
    The cache is off by default (``cache=True`` uses ``~/.omniscrape/llm_cache.db``). Raises
    ``LLMRefusalError``, ``LLMOutputError``, ``LLMBudgetError`` or ``LLMProviderError``.
    """
    run = _make_run(
        schema, provider=provider, mode=mode, client=client, cache=cache, budget=budget,
        instructions=instructions, input_mode=input_mode, max_input_tokens=max_input_tokens,
    )
    try:
        return await _extract_one(run, source, url)
    finally:
        await run.aclose()


async def extract_llm_many(
    sources: Sequence[Source],
    schema: type[M],
    *,
    provider: Any = None,
    mode: Literal["hybrid", "llm"] = "hybrid",
    client: Any = None,
    cache: Union[None, bool, str, Path, LLMCache] = None,
    budget: Optional[LLMBudget] = None,
    instructions: Optional[str] = None,
    input_mode: Mode = "auto",
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
    concurrency: int = 4,
    per_domain_concurrency: int = 2,
) -> list[Union[LLMResult[M], Exception]]:
    """``extract_llm`` over many sources with one shared provider, cache and budget.

    Always returns a list in input order whose items are a result or the exception that page raised, so one
    refusal or an exhausted budget never throws away pages already paid for.
    """
    if concurrency < 1 or per_domain_concurrency < 1:
        raise ConfigError("concurrency and per_domain_concurrency must be at least 1")
    from omniscrape.crawler.throttle import DomainThrottle

    run = _make_run(
        schema, provider=provider, mode=mode, client=client, cache=cache, budget=budget,
        instructions=instructions, input_mode=input_mode, max_input_tokens=max_input_tokens,
    )
    run.throttle = DomainThrottle(per_domain_concurrency=per_domain_concurrency)
    sem = asyncio.Semaphore(concurrency)

    async def one(src: Source) -> Any:
        async with sem:
            try:
                return await _extract_one(run, src, None)
            except Exception as e:      # BaseException (cancellation, KeyboardInterrupt) still propagates
                return e

    try:
        return list(await asyncio.gather(*(one(s) for s in sources)))
    finally:
        await run.aclose()


def extract_llm_sync(source: Source, schema: type[M], **kwargs: Any) -> LLMResult[M]:
    """Blocking ``extract_llm``. Any provider's ``aclose()`` runs on the same event loop as its calls."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise ConfigError("extract_llm_sync cannot run inside an event loop; use `await extract_llm(...)`")
    provider = kwargs.get("provider")

    async def go() -> LLMResult[M]:
        try:
            return await extract_llm(source, schema, **kwargs)
        finally:
            closer = getattr(provider, "aclose", None) if provider is not None else None
            if closer is not None:
                await closer()

    return asyncio.run(go())


class _NoProvider:
    """Stands in for a provider when only estimating: nothing is ever sent."""

    name = ""
    model = ""


async def estimate_llm(
    source: Source,
    schema: type[M],
    *,
    provider: Any = None,
    mode: Literal["hybrid", "llm"] = "hybrid",
    client: Any = None,
    url: Optional[str] = None,
    instructions: Optional[str] = None,
    input_mode: Mode = "auto",
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
) -> dict[str, Any]:
    """What ``extract_llm`` would do for this page, without calling any model (a URL is still fetched).

    Token counts are the deterministic ~3-characters-per-token estimate, not the provider's tokenizer.
    ``est_max_cost_usd`` is a rough worst-case estimate (not a guarantee), only given when the provider carries a
    price for its model: two attempts' input plus the full output of both attempts; it ignores prompt-cache
    pricing and server-side fallback re-runs.
    """
    run = _make_run(
        schema, provider=provider if provider is not None else _NoProvider(), mode=mode, client=client, cache=None,
        budget=None, instructions=instructions, input_mode=input_mode, max_input_tokens=max_input_tokens,
    )
    try:
        prep = await _prepare(run, source, url)
        prov = run.provider
        out: dict[str, Any] = {
            "url": prep.page.url, "model_call_needed": prep.prompt is not None,
            "fields_from_rules": list(prep.plan.known),
            "fields_for_llm": list(prep.plan.missing) if prep.prompt is not None else [],
            "requested_model": getattr(prov, "model", "") or None, "est_input_tokens": 0,
            "input_truncated": False, "max_output_tokens": getattr(prov, "max_tokens", None),
            "est_max_cost_usd": None, "warnings": prep.warnings,
        }
        if prep.prompt is not None:
            out["est_input_tokens"] = prep.prompt.est_tokens
            out["input_truncated"] = prep.prompt.truncated
            prices = getattr(prov, "prices", None) or {}
            price = prices.get(getattr(prov, "model", ""))
            if price is not None and out["max_output_tokens"]:
                # worst case without cache or fallback effects: two attempts' input, plus the first attempt's full
                # output and a second attempt at the larger truncation-retry limit
                retry_out = _bigger_max_tokens(prov) or out["max_output_tokens"]
                usage = LLMUsage(input_tokens=prep.prompt.est_tokens * 2,
                                 output_tokens=out["max_output_tokens"] + retry_out)
                out["est_max_cost_usd"] = round(price.cost(usage), 6)
        return out
    finally:
        await run.aclose()
