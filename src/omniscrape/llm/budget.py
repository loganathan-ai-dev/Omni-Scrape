"""A shared token / cost / request budget for LLM calls (one per crawl or batch)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Optional

from omniscrape.exceptions import ConfigError, LLMBudgetError
from omniscrape.llm.models import LLMUsage


class _Reservation:
    def __init__(self) -> None:
        self.usage: Optional[LLMUsage] = None


class LLMBudget:
    """Limits on total tokens, total cost and number of requests, safe to share across tasks and threads.

    Before every call the pipeline *reserves* an estimate of the call's input tokens in one synchronous step
    (no ``await`` between the check and the reservation), so concurrent calls cannot all slip past the limit;
    the overshoot is bounded by the output of calls already in flight. Cost limits fail closed: once a call
    came back without a price, ``max_cost_usd`` can no longer be enforced and further calls raise
    ``LLMBudgetError`` (pass ``prices=`` to the provider, or limit ``max_tokens`` instead).
    """

    def __init__(
        self,
        *,
        max_tokens: Optional[int] = None,
        max_cost_usd: Optional[float] = None,
        max_requests: Optional[int] = None,
        parent: Optional[LLMBudget] = None,
    ):
        for name, value in (("max_tokens", max_tokens), ("max_cost_usd", max_cost_usd), ("max_requests", max_requests)):
            if value is not None and value <= 0:
                raise ConfigError(f"{name} must be positive")
        self.max_tokens = max_tokens
        self.max_cost_usd = max_cost_usd
        self.max_requests = max_requests
        self.parent = parent
        self.usage = LLMUsage()
        self.cost_usd = 0.0
        self.unpriced_requests = 0
        self._reserved = 0
        self._inflight = 0
        self._lock = threading.Lock()

    def _details(self) -> dict[str, object]:
        return {
            "tokens_used": self.usage.total_tokens, "max_tokens": self.max_tokens,
            "cost_usd": self.cost_usd, "max_cost_usd": self.max_cost_usd,
            "requests": self.usage.requests, "max_requests": self.max_requests,
        }

    def _check_locked(self, est_tokens: int) -> None:
        if self.max_tokens is not None and self.usage.total_tokens + self._reserved + est_tokens > self.max_tokens:
            raise LLMBudgetError("LLM token budget exhausted", self._details())
        if self.max_cost_usd is not None:
            if self.unpriced_requests:
                raise LLMBudgetError(
                    "LLM cost limit cannot be enforced: a call came back without a price "
                    "(pass prices= to the provider or set max_tokens instead)", self._details(),
                )
            if self.cost_usd >= self.max_cost_usd:
                raise LLMBudgetError("LLM cost budget exhausted", self._details())
        if self.max_requests is not None and self.usage.requests + self._inflight >= self.max_requests:
            raise LLMBudgetError("LLM request budget exhausted", self._details())

    def check(self, est_tokens: int = 0) -> None:
        with self._lock:
            self._check_locked(est_tokens)

    def _record_locked(self, usage: LLMUsage) -> None:
        self.usage = self.usage + usage
        if usage.cost_usd is None:
            self.unpriced_requests += max(usage.requests, 1)
        else:
            self.cost_usd += usage.cost_usd

    def record(self, usage: LLMUsage) -> None:
        with self._lock:
            self._record_locked(usage)
        if self.parent is not None:
            self.parent.record(usage)

    @contextmanager
    def reserve(self, est_tokens: int) -> Iterator[_Reservation]:
        """Check the limits and hold ``est_tokens`` while a call is in flight; set ``.usage`` on the result.

        With a ``parent`` the parent's limits are checked and reserved first, and the parent is charged the
        same usage afterwards, so a per-call budget nested in a server-wide budget enforces both.
        """
        res = _Reservation()
        with ExitStack() as stack:
            parent_res = stack.enter_context(self.parent.reserve(est_tokens)) if self.parent is not None else None
            with self._lock:
                self._check_locked(est_tokens)
                self._reserved += est_tokens
                self._inflight += 1
            try:
                yield res
            finally:
                with self._lock:
                    self._reserved -= est_tokens
                    self._inflight -= 1
                    if res.usage is not None:
                        self._record_locked(res.usage)
                if parent_res is not None:
                    parent_res.usage = res.usage

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return (
                (self.max_tokens is not None and self.usage.total_tokens >= self.max_tokens)
                or (self.max_cost_usd is not None and self.cost_usd >= self.max_cost_usd)
                or (self.max_requests is not None and self.usage.requests >= self.max_requests)
            )
