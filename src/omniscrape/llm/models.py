"""Plain data types shared by every LLM provider and the extraction pipeline."""

from __future__ import annotations

from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class LLMUsage(BaseModel):
    """Token accounting for one or more model calls. Costs are only filled when a price is known."""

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
        if self.cost_usd is None and other.cost_usd is None:
            cost: Optional[float] = None
        else:
            cost = (self.cost_usd or 0.0) + (other.cost_usd or 0.0)
        return LLMUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            requests=self.requests + other.requests,
            cost_usd=cost,
        )


class Completion(BaseModel, Generic[T]):
    """What a provider returns for one ``complete()`` call."""

    parsed: Optional[T] = None          # validated schema instance; None on refusal or truncation
    usage: LLMUsage = Field(default_factory=LLMUsage)
    stop_reason: str = ""               # provider's own stop reason, e.g. "end_turn", "max_tokens", "refusal"
    refusal: Optional[str] = None       # refusal text when the model declined
    model: str = ""                     # the model that actually answered (may differ if a fallback ran)
    raw_text: str = ""                  # unparsed text, kept for debugging and the retry prompt

    @property
    def truncated(self) -> bool:
        return self.stop_reason in {"max_tokens", "length"}


class LLMExtraction(BaseModel):
    """Provenance for a structured result produced (fully or partly) by a model."""

    data: dict[str, Any] = Field(default_factory=dict)
    fields_from_rules: list[str] = Field(default_factory=list)
    fields_from_llm: list[str] = Field(default_factory=list)
    model: str = ""
    usage: LLMUsage = Field(default_factory=LLMUsage)
    input_truncated: bool = False       # the page text was cut to fit the input limit
    cached: bool = False                # served from the result cache, no model call made
