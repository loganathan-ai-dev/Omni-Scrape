"""Classifier exports, imported on first use: ``omniscrape.classifier.detector`` does not load the fetchers."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omniscrape.classifier.detector import PageClassifier, assess_response, assess_result, detect_auth_expiry
    from omniscrape.classifier.models import (
        AuthExpiryInfo,
        ChallengeType,
        DefenseAssessment,
        DefenseProvider,
        EvidenceItem,
        LegacyVerdict,
        RecommendedAction,
    )
    from omniscrape.classifier.signatures import DEFENSE_RULESET_VERSION
    from omniscrape.classifier.strategies import EscalationStrategy

_LAZY_IMPORTS = {
    "PageClassifier": "detector",
    "assess_response": "detector",
    "assess_result": "detector",
    "detect_auth_expiry": "detector",
    "AuthExpiryInfo": "models",
    "ChallengeType": "models",
    "DefenseAssessment": "models",
    "DefenseProvider": "models",
    "EvidenceItem": "models",
    "LegacyVerdict": "models",
    "RecommendedAction": "models",
    "DEFENSE_RULESET_VERSION": "signatures",
    "EscalationStrategy": "strategies",
}
_SUBMODULES = ("classifiers", "detector", "models", "signatures", "strategies")

__all__ = [
    "PageClassifier",
    "EscalationStrategy",
    "AuthExpiryInfo",
    "ChallengeType",
    "DEFENSE_RULESET_VERSION",
    "DefenseAssessment",
    "DefenseProvider",
    "EvidenceItem",
    "LegacyVerdict",
    "RecommendedAction",
    "assess_response",
    "assess_result",
    "detect_auth_expiry",
]


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        return import_module(f"{__name__}.{name}")
    module = _LAZY_IMPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{module}"), name)      # not stored: a patched value must not outlive its patch


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__) | set(_SUBMODULES))
