"""Escalation strategy: decides whether a response should be re-fetched with a heavier tier.

Policy:
  * Tier 1 -> Tier 2 (JavaScript rendering) is automatic when a 2xx page is a client-side shell
    (``needs_rendering``: an empty app mount, a script that writes the page, skeletons). This is a
    rendering need, not an access-control issue.
  * A blocked response (a recognised challenge, CAPTCHA or access-denied page, a bare 403) is **never** escalated to a heavier
    tier and never retried: it is returned to the caller as an access restriction. (Earlier versions escalated it to the
    stealth tier with ``allow_stealth=True``; that is removed. ``allow_stealth`` is still accepted everywhere but does nothing.)
    The stealth tier (3) stays available as an explicit choice: ``tier=3`` or ``fetcher_options``.
"""

import threading
from typing import Optional

from omniscrape.classifier.detector import assess_result, detect_defense, has_clean_token, needs_rendering
from omniscrape.classifier.models import ChallengeType
from omniscrape.fetchers.base import BaseFetcher
from omniscrape.models import DefenseSystem, FetchResult, PageClassification, PageType
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.classifier.strategies")

_TIER_NAMES = {1: "FastFetcher", 2: "DynamicFetcher", 3: "StealthFetcher"}
_WARN_LOCK = threading.Lock()
_warned_allow_stealth = False

ALLOW_STEALTH_DEPRECATION = (
    "allow_stealth is deprecated and has no effect: a blocked page is no longer re-fetched with the stealth tier. "
    "Select the stealth tier explicitly with tier=3 (or fetcher_options={3: {...}}) if you are allowed to use it."
)


def warn_allow_stealth_deprecated() -> None:
    """Log the ``allow_stealth`` deprecation once per process (stderr, through the library logger; never stdout)."""
    global _warned_allow_stealth
    if _warned_allow_stealth:
        return
    with _WARN_LOCK:
        if _warned_allow_stealth:
            return
        _warned_allow_stealth = True
    logger.warning(ALLOW_STEALTH_DEPRECATION)


def is_blocked(result: FetchResult) -> bool:
    if result.defense_detected != DefenseSystem.NONE:
        return True
    if result.status_code in (403, 503, 999):       # 999: LinkedIn's bot response
        return True
    if result._diagnosed and has_clean_token(result):      # a built-in fetcher ran the same diagnosis on this very response
        return False                                       # (a copy changed since, e.g. new headers, fails the token and is re-assessed)
    return detect_defense(result.status_code, result.headers, result.html) != DefenseSystem.NONE


def is_clean_success(result: FetchResult) -> bool:
    """True for a 2xx / 3xx page a built-in fetcher already diagnosed (``_diagnosed``) and found clean (``defense_detected`` is
    ``NONE``): it cannot be a block, so callers on the ordinary success path skip ``assess_result`` (about 15 us per page).
    The fetcher's token must still match (``has_clean_token``), so a copy whose status, headers or body were changed after the
    diagnosis (``model_copy(update=...)``) is not trusted and is assessed in full."""
    return (result._diagnosed and result.defense_detected == DefenseSystem.NONE and 200 <= result.status_code < 400
            and has_clean_token(result))


def detected_block(result: FetchResult) -> bool:
    """True when ``result`` is a recognised access restriction: a challenge, CAPTCHA or access-denied page on any status (a 200
    included) or a bare 403 / 999. A plain 429 or 503 maintenance page, and a vendor's rate-limit page (``challenge_type ==
    RATE_LIMIT``), are not: those are paced by the ``Retry-After`` handling, not treated as blocks. Unlike ``is_blocked``, which
    keeps its legacy meaning (a bare 503 counts), this follows ``assess_result(result).blocked``."""
    if is_clean_success(result):
        return False
    assessment = assess_result(result)
    return assessment.blocked and assessment.challenge_type != ChallengeType.RATE_LIMIT


class EscalationStrategy:
    """Manages automatic fetcher escalation (JavaScript rendering only; never a block-triggered escalation)."""

    @staticmethod
    def next_tier(result: FetchResult, allow_stealth: bool = False) -> Optional[int]:
        """Return the tier to retry with, or None to keep this result. A blocked result is always kept: ``allow_stealth`` is
        accepted for compatibility and ignored (deprecated)."""
        if allow_stealth:
            warn_allow_stealth_deprecated()
        if is_blocked(result):
            logger.warning(f"Access restricted for {result.url} (HTTP {result.status_code}). Returning the response as it is.")
            return None

        if result.fetcher_tier == 1 and 200 <= result.status_code < 300 and result.status_code not in (204, 205):
            content_type = next((v for k, v in result.headers.items() if k.lower() == "content-type"), None)
            decision = needs_rendering(result.html, content_type)
            if decision.needs_js:
                logger.info(f"{result.url} needs a browser ({decision.reason})")
                return 2
        return None

    @staticmethod
    def should_escalate(result: FetchResult, allow_stealth: bool = False) -> Optional[str]:
        """Backward-compatible variant of ``next_tier`` returning a fetcher class name."""
        tier = EscalationStrategy.next_tier(result, allow_stealth=allow_stealth)
        return _TIER_NAMES.get(tier) if tier else None

    @staticmethod
    def initial_tier(classification: PageClassification, allow_stealth: bool = False) -> int:
        """The tier to start at: 2 for a client-rendered page, otherwise 1. An ``ANTI_BOT`` classification no longer selects the
        stealth tier (``allow_stealth`` is deprecated and ignored): pick ``tier=3`` yourself if you are allowed to use it."""
        if allow_stealth:
            warn_allow_stealth_deprecated()
        if classification.page_type == PageType.DYNAMIC_SPA:
            return 2
        return 1

    @staticmethod
    def get_initial_fetcher(classification: PageClassification, allow_stealth: bool = False) -> BaseFetcher:
        from omniscrape.fetchers.registry import create_fetcher

        return create_fetcher(EscalationStrategy.initial_tier(classification, allow_stealth))
