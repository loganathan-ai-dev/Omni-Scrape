"""OmniScrape hierarchical error taxonomy."""

from typing import Any, Optional


class OmniScrapeError(Exception):
    """Base exception for all OmniScrape errors."""

    def __init__(self, message: str, details: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


# 1. Network & Transport Errors
class NetworkError(OmniScrapeError):
    """Base network/transport exception (DNS, connection drop, timeout)."""
    retryable: bool = True


class ConnectionTimeoutError(NetworkError):
    """Request exceeded timeout duration."""
    pass


class DNSResolutionError(NetworkError):
    """Host could not be resolved (not retried: retrying rarely helps)."""
    retryable: bool = False


class SSLHandshakeError(NetworkError):
    """SSL/TLS negotiation failure (not retried)."""
    retryable: bool = False


# 2. Anti-Bot & Access Control Errors
class BlockedError(OmniScrapeError):
    """Target site blocked access or required interactive challenge."""
    retryable: bool = True
    escalate_tier: bool = True


class AntiBot403Error(BlockedError):
    """HTTP 403 Forbidden with anti-bot fingerprint (Cloudflare, DataDome, etc.)."""
    pass


class TurnstileChallengeError(BlockedError):
    """Unsolved Cloudflare Turnstile challenge encountered."""
    pass


class RateLimitError(BlockedError):
    """HTTP 429 Too Many Requests."""

    def __init__(self, message: str, retry_after: Optional[float] = None, details: Optional[dict[str, Any]] = None):
        super().__init__(message, details)
        self.retry_after = retry_after


# 3. Server Errors (5xx)
class ServerError(OmniScrapeError):
    """Target server responded with 5xx status code."""
    retryable: bool = True

    def __init__(self, message: str, status_code: int = 500, details: Optional[dict[str, Any]] = None,
                 retry_after: Optional[float] = None):
        super().__init__(message, details)
        self.status_code = status_code
        self.retry_after = retry_after        # seconds from the response's Retry-After; ``with_retry`` honours it (capped at 60 s)


# 4. Parsing & Extraction Errors
class ParseError(OmniScrapeError):
    """DOM, HTML, or schema extraction failure."""
    retryable: bool = False


class SelectorNotFoundError(ParseError):
    """Element could not be found with specified selector and adaptive healing failed."""
    pass


class SchemaValidationError(ParseError):
    """Extracted data does not match the target schema."""
    pass


# 5. Configuration & Resilience Errors
class ConfigError(OmniScrapeError):
    """Invalid user configuration, bad proxy, or missing credentials."""
    retryable: bool = False


class PageActionError(OmniScrapeError):
    """A ``page_action`` callable raised. Not retried: it may have side effects (clicks, form posts)."""
    retryable: bool = False


class CircuitBreakerOpenError(OmniScrapeError):
    """Circuit breaker is open for the target domain."""
    retryable: bool = False


# 7. LLM extraction errors
class LLMError(OmniScrapeError):
    """Base exception for the optional LLM extraction layer."""
    retryable: bool = False


class LLMNotInstalledError(LLMError, ImportError):
    """The provider SDK (``anthropic`` or ``litellm``) is not installed; the message names the extra to install."""


class LLMRefusalError(LLMError):
    """The model declined to answer (a safety refusal). The refusal text, when given, is in ``details``."""


class LLMOutputError(LLMError):
    """The model's output could not be parsed or did not validate against the requested schema."""


class LLMBudgetError(LLMError):
    """The configured token or cost budget would be exceeded; no further model calls are made."""


class LLMProviderError(LLMError):
    """The provider's API call failed (after the SDK's own retries). Adapters wrap SDK errors in this."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: Optional[int] = None,
        details: Optional[dict[str, Any]] = None,
    ):
        super().__init__(message, details)
        self.retryable = retryable
        self.status_code = status_code


class SchemaGenerationError(LLMOutputError):
    """``generate_schema`` could not produce selectors that validate on the sample pages.

    ``details`` holds ``report`` (what failed on which page), ``usage`` and ``generated`` (the best attempt).
    """
