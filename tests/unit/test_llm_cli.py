"""LLM CLI: extract --json-schema/--llm, generated schemas, schema generate, exit codes, clean stdout."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omniscrape.cli.main import cli
from omniscrape.exceptions import LLMNotInstalledError, LLMProviderError
from omniscrape.llm import Completion, LLMUsage, factory
from omniscrape.llm.jsonschema import json_schema_to_model
from omniscrape.llm.schema_gen import answer_model

PAD = "<p>" + "Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 6 + "</p>"
LD = ('{"@context":"https://schema.org","@type":"Product","name":"Mug",'
      '"offers":{"@type":"Offer","price":"9.5","priceCurrency":"USD"}}')


def detail(i):
    return (f'<html><head><title>Mug {i}</title></head><body><nav><a href="/">Home</a></nav>'
            f'<h1 class="product-title">Mug {i}</h1><span class="price">${i}.99</span>{PAD}</body></html>')


PAGES = {
    "/ld": f'<html><head><title>Mug</title><script type="application/ld+json">{LD}</script></head>'
           f"<body><h1>Mug</h1>{PAD}</body></html>",
    "/p1": detail(1), "/p2": detail(2), "/p3": detail(3),
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = PAGES.get(self.path.split("?")[0])
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


MUG_SCHEMA = {"type": "object", "title": "Mug", "required": ["name", "price", "material"], "properties": {
    "name": {"type": "string"}, "price": {"type": "number"}, "material": {"type": "string"}}}
GEN_SCHEMA = {"type": "object", "title": "Item", "required": ["title", "price"], "properties": {
    "title": {"type": "string"}, "price": {"type": "number"}}}
USAGE = LLMUsage(input_tokens=900, output_tokens=100, requests=1, cost_usd=0.01)


class FakeProvider:
    name = "fake"
    model = "fake-1"
    max_tokens = 1000
    max_output_tokens = 4000

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []
        self.closed = 0

    async def complete(self, system, user, schema, max_tokens=None):
        self.calls.append(SimpleNamespace(user=user, schema=schema))
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(step, Exception):
            raise step
        return step(schema) if callable(step) else step

    async def aclose(self):
        self.closed += 1


def reply(**data):
    def make(schema):
        parsed = schema.model_validate(data)
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(by_alias=True), usage=USAGE,
                          stop_reason="end_turn", model="fake-1")
    return make


def leaf(css="", attr="", kind="text", example="", found=True):
    return {"found": found, "css": css, "xpath": "", "attr": attr, "kind": kind, "example": example}


GEN_ANSWER = {"title": leaf(".product-title", example="Mug 1"), "price": leaf(".price", kind="price", example="1.99")}


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def schema_file(tmp_path):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(MUG_SCHEMA), encoding="utf-8")
    return str(p)


@pytest.fixture
def install(monkeypatch):
    def _install(provider):
        monkeypatch.setitem(factory._FACTORIES, "fake", lambda model, opts: provider)
        return provider
    monkeypatch.delenv("OMNISCRAPE_LLM_MODEL", raising=False)
    return _install


def test_help_lists_the_schema_group(runner):
    assert "schema" in runner.invoke(cli, ["--help"]).output
    out = runner.invoke(cli, ["extract", "--help"]).output
    for flag in ("--json-schema", "--llm", "--dry-run", "--max-cost", "--cache", "--mode", "--no-heal"):
        assert flag in out


def test_llm_extraction_prints_one_json_document_and_rules_fill_what_they_can(runner, site, schema_file, install):
    p = install(FakeProvider(reply(material="stoneware")))
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file, "--llm", "fake"])
    assert res.exit_code == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["data"] == {"name": "Mug", "price": 9.5, "material": "stoneware"}
    assert out["fields_from_rules"] == ["name", "price"] and out["fields_from_llm"] == ["material"]
    assert out["usage"]["requests"] == 1 and out["provider"] == "fake" and out["cached"] is False
    assert len(p.calls) == 1 and p.closed == 1
    assert "request(s)" in res.stderr            # the human summary goes to stderr


def test_dry_run_makes_no_model_call(runner, site, schema_file, install):
    p = install(FakeProvider(RuntimeError("must not be called")))
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file, "--llm", "fake", "--dry-run"])
    assert res.exit_code == 0, res.stderr
    est = json.loads(res.stdout)
    assert est["dry_run"] is True and est["model_call_needed"] and est["fields_for_llm"] == ["material"]
    assert est["est_input_tokens"] > 0 and p.calls == []


def test_dry_run_needs_no_llm_option(runner, site, schema_file, install):
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file, "--dry-run"])
    assert res.exit_code == 0 and json.loads(res.stdout)["model_call_needed"] is True


def test_output_file_option(runner, site, schema_file, install, tmp_path):
    install(FakeProvider(reply(material="x")))
    out = tmp_path / "out.json"
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file, "--llm", "fake", "-o", str(out)])
    assert res.exit_code == 0 and res.stdout.strip() == "" and json.loads(out.read_text(encoding="utf-8"))["data"]


@pytest.mark.parametrize("args,code", [
    (["--llm", "fake"], 2),                                      # --llm without --json-schema
    ([], 2),                                                     # neither --schema nor --json-schema
])
def test_usage_errors_exit_2_with_empty_stdout(runner, site, install, args, code):
    install(FakeProvider())
    res = runner.invoke(cli, ["extract", f"{site}/ld", *args])
    assert res.exit_code == code and res.stdout == ""


def test_json_schema_without_a_model_is_a_usage_error(runner, site, schema_file, install):
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file])
    assert res.exit_code == 2 and res.stdout == "" and "--llm" in res.stderr


def test_unsupported_json_schema_is_a_usage_error(runner, site, tmp_path, install):
    install(FakeProvider())
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"type": "object", "properties": {"a": {"$ref": "#/x"}}}), encoding="utf-8")
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", str(bad), "--llm", "fake"])
    assert res.exit_code == 2 and res.stdout == "" and "$ref" in res.stderr


def test_css_schema_cannot_be_mixed_with_json_schema(runner, site, schema_file, tmp_path, install):
    css = tmp_path / "css.json"
    css.write_text(json.dumps({"title": "h1::text"}), encoding="utf-8")
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--schema", str(css), "--json-schema", schema_file])
    assert res.exit_code == 2 and res.stdout == ""


def _fails(runner, site, schema_file, install, provider, extra=()):
    install(provider)
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file, "--llm", "fake", *extra])
    assert res.stdout == "", res.stdout
    return res


def test_budget_exhaustion_exits_3(runner, site, schema_file, install):
    res = _fails(runner, site, schema_file, install, FakeProvider(reply(material="x")), ("--max-total-tokens", "5"))
    assert res.exit_code == 3 and "LLMBudgetError" in res.stderr


def test_refusal_exits_4_and_reports_tokens(runner, site, schema_file, install):
    refuse = Completion(refusal="cyber", usage=USAGE, stop_reason="refusal", model="fake-1")
    res = _fails(runner, site, schema_file, install, FakeProvider(refuse))
    assert res.exit_code == 4 and "tokens spent: 1000" in res.stderr


def test_bad_model_output_exits_5(runner, site, schema_file, install):
    bad = Completion(error="bad", raw_text="{", usage=USAGE, stop_reason="end_turn", model="fake-1")
    res = _fails(runner, site, schema_file, install, FakeProvider(bad))
    assert res.exit_code == 5 and "LLMOutputError" in res.stderr


def test_provider_error_exits_6(runner, site, schema_file, install):
    res = _fails(runner, site, schema_file, install, FakeProvider(LLMProviderError("down", retryable=True)))
    assert res.exit_code == 6


def test_missing_sdk_exits_7_with_the_install_hint(runner, site, schema_file, monkeypatch):
    def boom(model, opts):
        raise LLMNotInstalledError('Claude support needs the anthropic SDK: pip install "omni-scraper[claude]"')

    monkeypatch.setitem(factory._FACTORIES, "fake", boom)
    res = runner.invoke(cli, ["extract", f"{site}/ld", "--json-schema", schema_file, "--llm", "fake"])
    assert res.exit_code == 7 and res.stdout == "" and "omni-scraper[claude]" in res.stderr


def test_generate_then_extract_with_the_generated_schema(runner, site, tmp_path, install):
    schema = tmp_path / "item.json"
    schema.write_text(json.dumps(GEN_SCHEMA), encoding="utf-8")
    gen_path = tmp_path / "gen.json"

    def answer(s):
        parsed = s.model_validate(GEN_ANSWER)
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(), usage=USAGE, stop_reason="end_turn",
                          model="fake-1")

    p = install(FakeProvider(answer))
    res = runner.invoke(cli, ["schema", "generate", f"{site}/p1", f"{site}/p2", f"{site}/p3",
                              "--json-schema", str(schema), "--llm", "fake", "-o", str(gen_path)])
    assert res.exit_code == 0, res.stderr
    assert res.stdout.strip() == "" and len(p.calls) == 1 and p.closed == 1
    assert "Generated schema" in res.stderr
    saved = json.loads(gen_path.read_text(encoding="utf-8"))
    assert saved["format_version"] == 1 and saved["selectors"]["price"]["type"] == "price"

    # the generated file is auto-detected: no model, no provider needed
    res = runner.invoke(cli, ["extract", f"{site}/p2", "--schema", str(gen_path)])
    assert res.exit_code == 0, res.stderr
    assert json.loads(res.stdout) == {"title": "Mug 2", "price": 2.99}
    res = runner.invoke(cli, ["extract", f"{site}/p3", "--schema", str(gen_path), "--json-schema", str(schema),
                              "--no-heal"])
    assert res.exit_code == 0 and json.loads(res.stdout) == {"title": "Mug 3", "price": 3.99}
    assert len(p.calls) == 1


def test_schema_generate_prints_the_schema_on_stdout_without_o(runner, site, tmp_path, install):
    schema = tmp_path / "item.json"
    schema.write_text(json.dumps(GEN_SCHEMA), encoding="utf-8")

    def answer(s):
        parsed = s.model_validate(GEN_ANSWER)
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(), usage=USAGE, stop_reason="end_turn",
                          model="fake-1")

    install(FakeProvider(answer))
    res = runner.invoke(cli, ["schema", "generate", f"{site}/p1", f"{site}/p2", "--json-schema", str(schema),
                              "--llm", "fake"])
    assert res.exit_code == 0 and json.loads(res.stdout)["schema_name"] == "Item"


def test_schema_generate_failure_exits_5_and_prints_the_report_to_stderr(runner, site, tmp_path, install):
    schema = tmp_path / "item.json"
    schema.write_text(json.dumps(GEN_SCHEMA), encoding="utf-8")
    bad = {**GEN_ANSWER, "price": leaf(".nope", kind="price")}

    def answer(s):
        parsed = s.model_validate(bad)
        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(), usage=USAGE, stop_reason="end_turn",
                          model="fake-1")

    install(FakeProvider(answer))
    res = runner.invoke(cli, ["schema", "generate", f"{site}/p1", f"{site}/p2", "--json-schema", str(schema),
                              "--llm", "fake"])
    assert res.exit_code == 5 and res.stdout == "" and "price" in res.stderr


def test_schema_generate_argument_errors_and_dry_run(runner, site, tmp_path, install):
    schema = tmp_path / "item.json"
    schema.write_text(json.dumps(GEN_SCHEMA), encoding="utf-8")
    install(FakeProvider(RuntimeError("must not be called")))
    res = runner.invoke(cli, ["schema", "generate", f"{site}/p1", "--json-schema", str(schema), "--llm", "fake"])
    assert res.exit_code == 2 and res.stdout == ""
    res = runner.invoke(cli, ["schema", "generate", f"{site}/p1", f"{site}/p2", "--json-schema", str(schema),
                              "--dry-run"])
    assert res.exit_code == 0 and json.loads(res.stdout)["pages"] == 2


def test_existing_css_schema_behaviour_is_unchanged(runner, site, tmp_path):
    css = tmp_path / "css.json"
    css.write_text(json.dumps({"title": "h1::text", "price": {"selector": ".price::text", "type": "price"}}),
                   encoding="utf-8")
    res = runner.invoke(cli, ["extract", f"{site}/p1", "--schema", str(css)])
    assert res.exit_code == 0 and json.loads(res.stdout) == {"title": "Mug 1", "price": 1.99}


def test_stdout_is_pure_json_in_a_real_subprocess(site, schema_file):
    code = (
        "import sys\n"
        "from types import SimpleNamespace\n"
        "from omniscrape.llm import Completion, LLMUsage, factory\n"
        "class P:\n"
        "    name='fake'; model='fake-1'; max_tokens=1000\n"
        "    async def complete(self, system, user, schema, max_tokens=None):\n"
        "        parsed = schema.model_validate({'material': 'stoneware'})\n"
        "        print('NOISE ON STDOUT FROM A PROVIDER')\n"
        "        return Completion(parsed=parsed, raw_text=parsed.model_dump_json(), usage=LLMUsage(requests=1),"
        " stop_reason='end_turn', model='fake-1')\n"
        "factory._FACTORIES['fake'] = lambda model, opts: P()\n"
        "from omniscrape.cli.main import cli\n"
        f"cli(['extract', {site + '/ld'!r}, '--json-schema', {schema_file!r}, '--llm', 'fake'])\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    # a provider that prints is its own problem; the CLI itself must add nothing else to stdout
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines[0] == "NOISE ON STDOUT FROM A PROVIDER"
    assert json.loads("\n".join(lines[1:]))["data"]["material"] == "stoneware"


def test_litellm_dry_run_keeps_stdout_clean(site, schema_file):
    pytest.importorskip("litellm")
    proc = subprocess.run(
        [sys.executable, "-m", "omniscrape.cli.main", "extract", f"{site}/ld", "--json-schema", schema_file,
         "--llm", "litellm:openai/gpt-4o-mini", "--dry-run"],
        capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-500:]
    assert json.loads(proc.stdout)["dry_run"] is True


def test_converter_model_matches_what_the_cli_uses():
    assert json_schema_to_model(MUG_SCHEMA) is json_schema_to_model(MUG_SCHEMA)
    assert answer_model(json_schema_to_model(GEN_SCHEMA)) is answer_model(json_schema_to_model(GEN_SCHEMA))
