"""OmniScrape LLM extraction in the ``extract`` suite. OPT-IN: every document is a paid model call.

Two tools use this adapter:

* ``omniscrape-llm``: ``mode="llm"``, the model fills every field from the page (what the model alone can do).
* ``omniscrape-llm-hybrid``: ``mode="hybrid"``, rule extractors first, the model only for the missing fields.

Neither runs unless ``OMNISCRAPE_BENCH_LLM=1`` is set and credentials exist (``ANTHROPIC_API_KEY`` or an
``ant auth login`` profile). The model is ``OMNISCRAPE_BENCH_LLM_MODEL`` (default ``claude:claude-haiku-5-5``; any
``make_provider`` spec works). Token usage and cost per document are returned under the reserved ``_usage`` key and
summed by the suite. LLM output is not deterministic: expect small differences between runs.
"""

import asyncio
import os
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from benchmarks.adapters.base import ToolAdapter

ENABLE_ENV = "OMNISCRAPE_BENCH_LLM"
MODEL_ENV = "OMNISCRAPE_BENCH_LLM_MODEL"
DEFAULT_MODEL = "claude:claude-haiku-5-5"
MAX_OUTPUT_TOKENS = 2000


class ProductOut(BaseModel):
    title: Optional[str] = Field(None, description="the product's name")
    price: Optional[float] = Field(None, description="current selling price as a plain number, no currency symbol")
    currency: Optional[str] = Field(None, description="ISO 4217 code such as USD or EUR")
    brand: Optional[str] = None
    sku: Optional[str] = Field(None, description="the seller's SKU or product code")
    rating: Optional[float] = Field(None, description="average rating as shown on the page")
    review_count: Optional[int] = None
    availability: Optional[str] = Field(None, description="InStock or OutOfStock")


class ArticleOut(BaseModel):
    title: Optional[str] = Field(None, description="the article's headline")
    author: Optional[str] = Field(None, description="author name(s)")
    published_date: Optional[str] = Field(None, description="publication date as YYYY-MM-DD")


def build_provider(spec: Optional[str] = None) -> Any:
    """The benchmark's provider: Claude with fallbacks off (a fallback would change the model under test)."""
    spec = spec or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
    if spec == "claude" or spec.startswith(("claude:", "claude-")):
        from omniscrape.llm.providers.claude import ClaudeProvider

        model = spec.split(":", 1)[1] if ":" in spec else ("" if spec == "claude" else spec)
        kwargs: dict[str, Any] = {"fallbacks": None, "effort": "low", "max_tokens": MAX_OUTPUT_TOKENS}
        return ClaudeProvider(model, **kwargs) if model else ClaudeProvider(**kwargs)
    from omniscrape.llm.factory import make_provider

    return make_provider(spec, max_tokens=MAX_OUTPUT_TOKENS)


def has_anthropic_credentials() -> bool:
    """Best-effort check that the Anthropic SDK will find credentials (env vars or an ``ant auth login`` profile)."""
    env = os.environ
    if any(env.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
                                "ANTHROPIC_FEDERATION_RULE_ID")):
        return True
    candidates = [Path.home() / ".config" / "anthropic"]
    if env.get("APPDATA"):
        candidates.append(Path(env["APPDATA"]) / "anthropic")
    return any(p.exists() for p in candidates)


class OmniScrapeLLMAdapter(ToolAdapter):
    package = "omni-scraper"
    suites = frozenset({"extract"})

    def __init__(self, mode: str = "llm", provider: Any = None):
        self.mode = mode
        self._provider = provider
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def version(self) -> str:
        base = super().version()
        model = getattr(self._provider, "model", "") or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        return f"{base} ({self.mode}, {model})"

    def prepare(self) -> None:
        if os.environ.get(ENABLE_ENV) != "1":
            raise RuntimeError(
                f"{self.name} makes paid LLM calls. Set {ENABLE_ENV}=1 (and ANTHROPIC_API_KEY or `ant auth login`) "
                "to run it, and start with --quick."
            )
        import omniscrape.llm  # noqa: F401

        if self._provider is None:
            self._provider = build_provider()
            if getattr(self._provider, "name", "") == "claude" and not has_anthropic_credentials():
                raise RuntimeError(
                    "no Anthropic credentials found. Set ANTHROPIC_API_KEY in the same terminal "
                    "(PowerShell: $env:ANTHROPIC_API_KEY='sk-ant-...'; cmd: set ANTHROPIC_API_KEY=...) "
                    "or run `ant auth login`, then run again."
                )
        # one event loop for the whole run: the SDK client belongs to the loop it was first used on
        self._loop = asyncio.new_event_loop()

    def extract(self, html: str, url: str, kind: str) -> dict[str, Any]:
        from omniscrape.llm import extract_llm

        assert self._loop is not None, "prepare() was not called"
        schema = ProductOut if kind == "product" else ArticleOut
        result = self._loop.run_until_complete(
            extract_llm(html, schema, provider=self._provider, mode=self.mode, url=url)
        )
        pred = result.data.model_dump()
        u = result.usage
        pred["_usage"] = {
            "requests": u.requests, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
            "cache_read_tokens": u.cache_read_tokens, "cache_write_tokens": u.cache_write_tokens,
            "cost_usd": u.cost_usd, "model": result.model, "fields_from_rules": result.fields_from_rules,
            "fields_from_llm": result.fields_from_llm, "input_truncated": result.input_truncated,
        }
        return pred
