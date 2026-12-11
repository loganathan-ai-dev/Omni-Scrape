"""Optional LLM extraction layer (install an extra: ``omni-scraper[claude]`` or ``omni-scraper[llm]``)."""

from omniscrape.llm.base import LLMProvider
from omniscrape.llm.budget import LLMBudget
from omniscrape.llm.cache import LLMCache
from omniscrape.llm.dom import build_dom_prompt
from omniscrape.llm.factory import make_provider
from omniscrape.llm.input import PromptInput, build_prompt, build_retry_user, estimate_tokens
from omniscrape.llm.jsonschema import json_schema_to_model
from omniscrape.llm.models import Completion, LLMExtraction, LLMResult, LLMUsage, ModelPrice
from omniscrape.llm.pipeline import estimate_llm, extract_llm, extract_llm_many, extract_llm_sync
from omniscrape.llm.prompts import PROMPT_VERSION
from omniscrape.llm.providers.claude import ClaudeProvider
from omniscrape.llm.providers.litellm import LiteLLMProvider
from omniscrape.llm.schema_gen import (
    FieldReport,
    GeneratedSchema,
    extract_with,
    generate_schema,
    generate_schema_sync,
)

__all__ = [
    "PROMPT_VERSION", "ClaudeProvider", "Completion", "FieldReport", "GeneratedSchema", "LLMBudget", "LLMCache",
    "LLMExtraction", "LLMProvider", "LLMResult", "LLMUsage", "LiteLLMProvider", "ModelPrice", "PromptInput",
    "build_dom_prompt", "build_prompt", "build_retry_user", "estimate_llm", "estimate_tokens", "extract_llm",
    "extract_llm_many", "json_schema_to_model", "make_provider",
    "extract_llm_sync", "extract_with", "generate_schema", "generate_schema_sync",
]
