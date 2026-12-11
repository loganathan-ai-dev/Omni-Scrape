"""Optional LLM extraction layer (install an extra: ``omni-scraper[claude]`` or ``omni-scraper[llm]``)."""

from omniscrape.llm.base import LLMProvider
from omniscrape.llm.models import Completion, LLMExtraction, LLMUsage

__all__ = ["Completion", "LLMExtraction", "LLMProvider", "LLMUsage"]
