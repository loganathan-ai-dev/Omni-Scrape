"""The one interface every LLM backend implements.

A provider turns ``(system, user, schema)`` into a validated ``Completion``. Page text is untrusted, so
callers put it only in ``user``; ``system`` holds fixed instructions and is the part worth prompt-caching.
"""

from __future__ import annotations

from typing import Protocol, TypeVar, runtime_checkable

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

    async def complete(
        self,
        system: str,
        user: str,
        schema: type[S],
        max_tokens: int = 4096,
    ) -> Completion[S]:
        """Run one call and return the schema-validated result.

        Implementations must not raise for a model refusal or a truncated answer; they return a
        ``Completion`` with ``parsed=None`` and ``refusal`` / ``stop_reason`` set, so the pipeline decides
        what to do. Missing SDKs raise ``LLMNotInstalledError``; transport failures propagate.
        """
        ...
