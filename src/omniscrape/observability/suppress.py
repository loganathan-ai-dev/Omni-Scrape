"""Switch defense monitoring off for the library's own infrastructure requests (robots.txt, sitemaps).

Kept apart from ``observability.defense`` and dependency-free on purpose: the crawler modules can import it without paying for
the monitoring code when monitoring is off.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_SUPPRESSED: ContextVar[bool] = ContextVar("omniscrape_defense_suppressed", default=False)


@contextmanager
def suppress_defense_monitoring(on: bool = True) -> Iterator[None]:
    """No fetch outcome is recorded inside this block (per asyncio task: concurrent user fetches are still recorded).
    ``on=False`` switches recording back on inside such a block, for a user's own code (``on_challenge``)."""
    token = _SUPPRESSED.set(on)
    try:
        yield
    finally:
        _SUPPRESSED.reset(token)


def monitoring_suppressed() -> bool:
    return _SUPPRESSED.get()
