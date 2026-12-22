import subprocess
import sys

import pytest

import omniscrape

NEW = ["page_markdown", "estimate_llm", "extract_llm", "extract_llm_many", "extract_llm_sync", "generate_schema", "generate_schema_sync", "extract_with",
       "GeneratedSchema", "LLMBudget", "LLMCache", "LLMResult", "LLMUsage", "ClaudeProvider", "LiteLLMProvider",
       "make_provider", "json_schema_to_model"]


@pytest.mark.parametrize("name", NEW)
def test_new_names_are_exported_and_resolve(name):
    assert name in omniscrape.__all__ and name in omniscrape._LAZY_IMPORTS
    assert getattr(omniscrape, name) is not None


def test_every_name_in_all_resolves():
    for name in omniscrape.__all__:
        assert hasattr(omniscrape, name), name


def test_import_omniscrape_stays_light():
    code = (
        "import sys, omniscrape\n"
        "bad = [m for m in ('anthropic', 'litellm', 'omniscrape.llm', 'omniscrape.llm.pipeline') if m in sys.modules]\n"
        "assert not bad, bad\n"
        "omniscrape.make_provider; assert 'anthropic' not in sys.modules and 'litellm' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
