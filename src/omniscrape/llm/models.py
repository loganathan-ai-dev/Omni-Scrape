"""Plain data types shared by every LLM provider and the extraction pipeline."""

from __future__ import annotations

from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)


class LLMUsage(BaseModel):
    """Token accounting for one or more model calls.

    ``input_tokens`` counts **uncached** input only: providers whose API reports cached tokens inside the
    prompt total (OpenAI, LiteLLM) must subtract them, so ``total_tokens`` never counts a token twice.
    ``requests`` is the number of API calls. ``cost_usd`` stays ``None`` unless every call was priced.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    requests: int = 0
    cost_usd: Optional[float] = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_write_tokens

    def __add__(self, other: LLMUsage) -> LLMUsage:
        if not isinstance(other, LLMUsage):
            return NotImplemented
        # An empty LLMUsage() is the additive identity; otherwise one unpriced side makes the sum unknown.
        if self.cost_usd is None and other.cost_usd is None:
            cost: Optional[float] = None
        elif self.cost_usd is None and self.requests == 0 and self.total_tokens == 0:
            cost = other.cost_usd
        elif other.cost_usd is None and other.requests == 0 and other.total_tokens == 0:
            cost = self.cost_usd
        elif self.cost_usd is None or other.cost_usd is None:
            cost = None
        else:
            cost = self.cost_usd + other.cost_usd
        return LLMUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            requests=self.requests + other.requests,
            cost_usd=cost,
        )


class ModelPrice(BaseModel):
    """USD per million tokens for one model."""

    input: float
    output: float
    cache_read: float = 0.0
    cache_write: float = 0.0
    # Some models charge more for long prompts. Above this many prompt tokens the price does not apply and the
    # cost of that call is reported as unknown (``None``) rather than wrong.
    max_prompt_tokens: Optional[int] = None

    def covers(self, usage: LLMUsage) -> bool:
        if self.max_prompt_tokens is None:
            return True
        return usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens <= self.max_prompt_tokens

    def cost(self, usage: LLMUsage) -> float:
        return (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
        ) / 1_000_000


class Completion(BaseModel, Generic[T]):
    """What a provider returns for one ``complete()`` call.

    Providers never raise for a bad *answer*: a refusal, a truncated answer, invalid JSON or a schema
    mismatch all come back with ``parsed=None`` so the caller keeps ``usage`` (the call was billed) and can
    retry. For invalid JSON or a mismatch, ``raw_text`` and ``error`` are set; the pipeline raises
    ``LLMOutputError`` after its own retry. A refusal always sets ``refusal`` (the explanation, the category,
    or ``"refusal"``).
    """

    parsed: Optional[T] = None          # validated schema instance; None on refusal, truncation or bad output
    usage: LLMUsage = Field(default_factory=LLMUsage)
    stop_reason: str = ""               # provider's own stop reason, e.g. "end_turn", "max_tokens", "refusal"
    refusal: Optional[str] = None
    error: Optional[str] = None         # why `parsed` is None for invalid JSON / schema mismatch
    model: str = ""                     # the model that actually answered (may differ if a fallback ran)
    raw_text: str = ""                  # unparsed text, kept for debugging and the retry prompt

    @property
    def truncated(self) -> bool:
        return self.stop_reason in {"max_tokens", "length", "model_context_window_exceeded"}

    @property
    def refused(self) -> bool:
        return self.refusal is not None or self.stop_reason in {"refusal", "content_filter"}


class LLMExtraction(BaseModel):
    """Provenance for a structured result produced (fully or partly) by a model."""

    data: dict[str, Any] = Field(default_factory=dict)
    fields_from_rules: list[str] = Field(default_factory=list)
    fields_from_llm: list[str] = Field(default_factory=list)
    model: str = ""
    usage: LLMUsage = Field(default_factory=LLMUsage)
    input_truncated: bool = False       # the page text was cut to fit the input limit
    cached: bool = False                # served from the result cache, no model call made
    provider: str = ""
    requested_model: str = ""           # the model asked for (``model`` is the one that answered)
    warnings: list[str] = Field(default_factory=list)


class LLMResult(BaseModel, Generic[M]):
    """What ``extract_llm`` returns: the validated object plus where each field came from and what it cost."""

    data: M
    url: str = ""
    fields_from_rules: list[str] = Field(default_factory=list)
    fields_from_llm: list[str] = Field(default_factory=list)
    provider: str = ""
    requested_model: str = ""
    model: str = ""                     # the model that actually answered (a fallback may differ)
    usage: LLMUsage = Field(default_factory=LLMUsage)
    cached: bool = False
    input_truncated: bool = False
    omitted_chars: int = 0
    input_mode: str = ""
    warnings: list[str] = Field(default_factory=list)

    def to_extraction(self) -> LLMExtraction:
        """The JSON-serialisable provenance record (``data`` dumped by alias)."""
        return LLMExtraction(
            data=self.data.model_dump(mode="json", by_alias=True),
            fields_from_rules=list(self.fields_from_rules),
            fields_from_llm=list(self.fields_from_llm),
            model=self.model,
            usage=self.usage,
            input_truncated=self.input_truncated,
            cached=self.cached,
            provider=self.provider,
            requested_model=self.requested_model,
            warnings=list(self.warnings),
        )
