import threading

import pytest

from omniscrape.exceptions import ConfigError, LLMBudgetError
from omniscrape.llm import LLMBudget, LLMUsage


def usage(tokens=100, cost=0.01, requests=1):
    return LLMUsage(input_tokens=tokens, requests=requests, cost_usd=cost)


def test_rejects_non_positive_limits():
    with pytest.raises(ConfigError):
        LLMBudget(max_tokens=0)


def test_token_limit_counts_usage_and_reservations():
    b = LLMBudget(max_tokens=1_000)
    with b.reserve(400) as r:
        r.usage = usage(300)
        with pytest.raises(LLMBudgetError):          # 400 reserved + 700 needed > 1000
            b.check(700)
    assert b.usage.total_tokens == 300
    b.check(700)                                      # reservation released, 300 used + 700 = 1000
    with pytest.raises(LLMBudgetError):
        b.check(701)


def test_an_estimate_larger_than_the_limit_raises_immediately():
    with pytest.raises(LLMBudgetError):
        with LLMBudget(max_tokens=100).reserve(101):
            pass


def test_request_limit_counts_inflight_calls():
    b = LLMBudget(max_requests=2)
    with b.reserve(1):
        with b.reserve(1):
            with pytest.raises(LLMBudgetError):
                b.check()


def test_cost_limit_and_fail_closed_when_unpriced():
    b = LLMBudget(max_cost_usd=0.015)
    b.record(usage(cost=0.01))
    b.check()
    b.record(usage(cost=0.01))
    with pytest.raises(LLMBudgetError, match="cost budget"):
        b.check()
    b2 = LLMBudget(max_cost_usd=100.0)
    b2.record(LLMUsage(input_tokens=5, requests=1, cost_usd=None))
    with pytest.raises(LLMBudgetError, match="cannot be enforced"):
        b2.check()
    LLMBudget(max_tokens=10).record(LLMUsage(requests=1))     # unpriced is fine without a cost limit


def test_reservation_is_released_when_the_call_raises():
    b = LLMBudget(max_tokens=1_000)
    with pytest.raises(RuntimeError):
        with b.reserve(900):
            raise RuntimeError("provider down")
    b.check(1_000)
    assert b._reserved == 0 and b._inflight == 0 and b.usage.requests == 0


def test_exhausted_flag():
    b = LLMBudget(max_tokens=100)
    assert not b.exhausted
    b.record(usage(100))
    assert b.exhausted


def test_thread_safe_totals():
    b = LLMBudget()

    def work():
        for _ in range(100):
            b.record(usage(1, 0.001))

    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert b.usage.total_tokens == 800 and b.usage.requests == 800 and abs(b.cost_usd - 0.8) < 1e-9


def test_child_budget_enforces_both_limits_and_charges_the_parent():
    server = LLMBudget(max_tokens=1_000)
    call = LLMBudget(max_tokens=600, parent=server)
    with call.reserve(100) as r:
        r.usage = usage(300)
    assert call.usage.total_tokens == 300 and server.usage.total_tokens == 300
    with pytest.raises(LLMBudgetError):                       # the call's own limit
        with LLMBudget(max_tokens=50, parent=server).reserve(100):
            pass
    other = LLMBudget(max_tokens=10_000, parent=server)
    with pytest.raises(LLMBudgetError):                       # the parent's limit: 300 used + 800 > 1000
        with other.reserve(800):
            pass
    assert server._reserved == 0 and other._reserved == 0


def test_child_release_when_its_own_check_fails_frees_the_parent_reservation():
    server = LLMBudget(max_tokens=1_000)
    with pytest.raises(LLMBudgetError):
        with LLMBudget(max_tokens=10, parent=server).reserve(500):
            pass
    assert server._reserved == 0 and server._inflight == 0
    call = LLMBudget(parent=server)
    call.record(usage(40))
    assert server.usage.total_tokens == 40
