"""MCP: the LLM tools exist only with OMNISCRAPE_MCP_LLM=1 and are budgeted per call and per server."""

import json

import pytest

from omniscrape.exceptions import LLMNotInstalledError
from omniscrape.llm import Completion, LLMUsage, factory
from tests.unit.test_llm_cli import GEN_ANSWER, GEN_SCHEMA, MUG_SCHEMA, FakeProvider, reply, site  # noqa: F401

fastmcp = pytest.importorskip("fastmcp")
from fastmcp.client import Client  # noqa: E402

from omniscrape.mcp.server import build_server, run_mcp_server  # noqa: E402

BASE = {"scrape_url", "scrape_product", "scrape_article", "get_markdown", "map_site", "extract_entities",
        "extract_schema", "extract_listings", "get_links", "crawl_site", "screenshot"}
USAGE = LLMUsage(input_tokens=900, output_tokens=100, requests=1, cost_usd=0.01)


@pytest.fixture
def enabled(monkeypatch):
    for name in ("OMNISCRAPE_MCP_LLM_MAX_TOKENS", "OMNISCRAPE_MCP_LLM_MAX_COST", "OMNISCRAPE_MCP_LLM_CALL_MAX_TOKENS",
                 "OMNISCRAPE_MCP_LLM_CACHE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM", "1")
    monkeypatch.setenv("OMNISCRAPE_LLM_MODEL", "fake")

    def install(provider):
        monkeypatch.setitem(factory._FACTORIES, "fake", lambda model, opts: provider)
        return provider
    return install


async def _tools(server):
    async with Client(server) as client:
        return {t.name for t in await client.list_tools()}


async def _call(server, name, args):
    async with Client(server) as client:
        return (await client.call_tool(name, args)).content[0].text


async def test_llm_tools_are_absent_without_the_env_var(monkeypatch):
    monkeypatch.delenv("OMNISCRAPE_MCP_LLM", raising=False)
    assert await _tools(build_server()) == BASE
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM", "0")
    assert await _tools(build_server()) == BASE


async def test_llm_tools_appear_with_the_env_var(enabled):
    enabled(FakeProvider())
    assert await _tools(build_server()) == BASE | {"extract_llm", "generate_schema"}


async def test_extract_llm_returns_json_with_provenance(enabled, site):  # noqa: F811
    p = enabled(FakeProvider(reply(material="stoneware")))
    out = json.loads(await _call(build_server(), "extract_llm", {"url": f"{site}/ld", "json_schema": MUG_SCHEMA}))
    assert out["data"] == {"name": "Mug", "price": 9.5, "material": "stoneware"}
    assert out["fields_from_llm"] == ["material"] and len(p.calls) == 1


async def test_error_pages_never_reach_the_model(enabled, site):  # noqa: F811
    p = enabled(FakeProvider(reply(material="x")))
    with pytest.raises(Exception, match="HTTP 404"):
        await _call(build_server(), "extract_llm", {"url": f"{site}/missing", "json_schema": MUG_SCHEMA})
    assert p.calls == []


async def test_bad_json_schema_is_a_tool_error(enabled, site):  # noqa: F811
    enabled(FakeProvider())
    bad = {"type": "object", "properties": {"a": {"$ref": "#/x"}}}
    with pytest.raises(Exception, match=r"\$ref"):
        await _call(build_server(), "extract_llm", {"url": f"{site}/ld", "json_schema": bad})


async def test_per_call_budget_limits_one_call(enabled, monkeypatch, site):  # noqa: F811
    enabled(FakeProvider(reply(material="x")))
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM_CALL_MAX_TOKENS", "5")
    with pytest.raises(Exception, match="LLMBudgetError"):
        await _call(build_server(), "extract_llm", {"url": f"{site}/ld", "json_schema": MUG_SCHEMA})


async def test_server_budget_is_shared_across_calls(enabled, monkeypatch, site):  # noqa: F811
    p = enabled(FakeProvider(reply(material="x")))
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM_MAX_TOKENS", "1100")      # one call used 1000, the next needs more
    server = build_server()
    ok = json.loads(await _call(server, "extract_llm", {"url": f"{site}/ld", "json_schema": MUG_SCHEMA}))
    assert ok["usage"]["input_tokens"] == 900
    with pytest.raises(Exception, match="LLMBudgetError"):
        await _call(server, "extract_llm", {"url": f"{site}/ld", "json_schema": MUG_SCHEMA})
    assert len(p.calls) == 1


async def test_generate_schema_tool(enabled, site):  # noqa: F811
    def answer(s):
        parsed = s.model_validate(GEN_ANSWER)
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(), usage=USAGE, stop_reason="end_turn",
                          model="fake-1")

    p = enabled(FakeProvider(answer))
    out = json.loads(await _call(build_server(), "generate_schema",
                                 {"urls": [f"{site}/p1", f"{site}/p2"], "json_schema": GEN_SCHEMA}))
    assert out["selectors"]["price"]["type"] == "price" and len(p.calls) == 1
    with pytest.raises(Exception, match="between 2 and"):
        await _call(build_server(), "generate_schema", {"urls": [f"{site}/p1"], "json_schema": GEN_SCHEMA})


def test_missing_sdk_stops_the_server_with_the_install_hint(monkeypatch):
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM", "1")
    monkeypatch.setenv("OMNISCRAPE_LLM_MODEL", "fake")

    def boom(model, opts):
        raise LLMNotInstalledError('Claude support needs the anthropic SDK: pip install "omni-scraper[claude]"')

    monkeypatch.setitem(factory._FACTORIES, "fake", boom)
    with pytest.raises(SystemExit, match=r"omni-scraper\[claude\]"):
        run_mcp_server()


def test_bad_budget_env_values_fail_at_startup(enabled, monkeypatch):
    enabled(FakeProvider())
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM_MAX_TOKENS", "lots")
    with pytest.raises(SystemExit, match="OMNISCRAPE_MCP_LLM_MAX_TOKENS"):
        run_mcp_server()


@pytest.mark.parametrize("value", ["0", "false", "No", "off", "  "])
def test_cache_env_off_values_never_create_a_file(enabled, monkeypatch, tmp_path, value):
    enabled(FakeProvider())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM_CACHE", value)
    build_server()
    assert list(tmp_path.iterdir()) == []


def test_cache_env_path_value_creates_that_file(enabled, monkeypatch, tmp_path):
    enabled(FakeProvider())
    db = tmp_path / "mcp-cache.db"
    monkeypatch.setenv("OMNISCRAPE_MCP_LLM_CACHE", str(db))
    build_server()
    assert db.exists()
