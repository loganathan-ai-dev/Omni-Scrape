"""The one interface every LLM backend implements.

A provider turns ``(system, user, schema)`` into a validated ``Completion``. Page text is untrusted, so
callers put it only in ``user``; ``system`` holds fixed instructions and is the part worth prompt-caching.
"""

from __future__ import annotations

from typing import Optional, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

from omniscrape.llm.models import Completion

S = TypeVar("S", bound=BaseModel)


@runtime_checkable
class LLMProvider(Protocol):
    """Structured-output completion backend (native Claude, LiteLLM, or your own)."""

    #: Short backend label used in logs and cache keys, e.g. ``"claude"`` or ``"litellm"``.
    name: str
    #: Model identifier sent to the backend; part of the result-cache key.
    model: str
    # Optional extras the pipeline uses when a provider has them (not part of the protocol): ``max_tokens``
    # (default output limit), ``max_output_tokens`` (hard ceiling for a truncation retry), ``cache_identity``
    # (str: model plus sampling options, for cache keys) and ``aclose()`` (async cleanup).

    async def complete(
        self,
        system: str,
        user: str,
        schema: type[S],
        max_tokens: Optional[int] = None,
    ) -> Completion[S]:
        """Run one call and return the schema-validated result.

        ``max_tokens=None`` means the provider's own default (sized for reasoning models, whose thinking
        counts toward the limit). A refusal, a truncated answer, invalid JSON or a schema mismatch return a
        ``Completion`` with ``parsed=None`` (see ``Completion``) so the pipeline keeps the usage and decides
        what to do. Failures of the call itself raise ``LLMProviderError``; a missing SDK raises
        ``LLMNotInstalledError``. Adapters wrap SDK exceptions, so callers never import an SDK's errors.
        """
        ...
