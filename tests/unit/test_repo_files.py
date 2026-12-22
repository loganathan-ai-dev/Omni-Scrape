"""Repository-consistency checks: skills in sync, manifests valid, README numbers match published data.

These read files outside ``src/``, so they only run from a git checkout (the sdist ships no tests).
"""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PUBLISHED = ROOT / "benchmarks" / "published" / "2026-12-11-rival-recheck"
README = ROOT / "README.md"

pytestmark = pytest.mark.skipif(not (ROOT / "pyproject.toml").exists(), reason="needs a git checkout")


def _load(name: str) -> dict:
    return json.loads((PUBLISHED / f"{name}.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ skills
def test_claude_skill_is_an_exact_copy_of_the_agents_skill():
    spec = importlib.util.spec_from_file_location("sync_skills", ROOT / "scripts" / "sync_skills.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for target in module.TARGETS:
        assert module.differences(module.SOURCE, target) == [], "run: python scripts/sync_skills.py"


def test_skill_frontmatter_is_valid():
    text = (ROOT / ".agents/skills/omniscrape/SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: omniscrape\ndescription: ")


def test_skill_uses_current_action_keys_and_pypi_name():
    cheat = (ROOT / ".agents/skills/omniscrape/references/api_cheatsheet.md").read_text(encoding="utf-8")
    assert '"milliseconds"' in cheat and '"ms"' not in cheat
    for md in ROOT.glob(".agents/**/*.md"):
        assert "omniscrape[" not in md.read_text(encoding="utf-8"), f"{md}: use omni-scraper[extra]"


# ------------------------------------------------------------------ manifests
@pytest.mark.parametrize("path", [".claude-plugin/plugin.json", ".claude-plugin/marketplace.json", ".mcp.json"])
def test_json_manifests_parse(path):
    file = ROOT / path
    if not file.exists():
        pytest.skip(f"{path} not present")
    assert isinstance(json.loads(file.read_text(encoding="utf-8")), dict)


def test_plugin_manifest_matches_package_version():
    manifest = ROOT / ".claude-plugin" / "plugin.json"
    if not manifest.exists():
        pytest.skip("no plugin manifest")
    from omniscrape import __version__

    assert json.loads(manifest.read_text(encoding="utf-8"))["version"] == __version__


# ------------------------------------------------------------------ packaging metadata
def test_distribution_name_and_single_version_source():
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["name"] == "omni-scraper"
    assert "version" in project["dynamic"] and "version" not in project
    assert project["license"] == "MIT"
    assert not {"orjson", "beautifulsoup4"} & {d.split(">")[0] for d in project["dependencies"]}
    assert (ROOT / "src/omniscrape/py.typed").exists()


# ------------------------------------------------------------------ README <-> published benchmark data
def test_readme_benchmark_numbers_match_published_json():
    readme = README.read_text(encoding="utf-8")
    adaptive, parse, crawl = _load("adaptive"), _load("parse"), _load("crawl")
    render, markdown, extract = _load("render"), _load("markdown"), _load("extract")
    live = _load("live")

    omni, scrapling = adaptive["tools"]["omniscrape"], adaptive["tools"]["scrapling"]
    assert omni["groups"]["all"]["recovered"] == omni["groups"]["all"]["n"] == 1377
    assert f"{scrapling['groups']['all']['recovery_rate'] * 100:.1f}%" in readme  # 85.3%
    assert str(scrapling["groups"]["all"]["wrong"]) in readme  # 202
    assert f"{omni['ms_per_page_variant']:.1f}" in readme and f"{scrapling['ms_per_page_variant']:.1f}" in readme

    for tool in ("omniscrape", "scrapling"):
        assert f"{parse['tools'][tool]['docs_per_sec']:.1f}" in readme
        assert f"{crawl['tools'][tool]['pages_per_sec']:.1f}" in readme
        assert f"{adaptive['tools'][tool]['rss_after_import_mb']:.1f}" in readme
    assert f"{render['tools']['omniscrape-isolated']['pages_per_sec']:.2f}" in readme
    assert f"{render['tools']['omniscrape']['pages_per_sec']:.2f}" in readme
    assert f"{render['tools']['scrapling']['pages_per_sec']:.2f}" in readme

    for target in ("books", "quotes"):
        for tool in ("omniscrape", "scrapling"):
            assert f"{live['tools'][tool]['targets'][target]['pages_per_sec']:.2f}" in readme

    for tool in ("omniscrape", "trafilatura"):
        assert f"{markdown['tools'][tool]['groups']['all']['f1']:.4f}" in readme
        assert f"{markdown['tools'][tool]['groups']['holdout']['f1']:.4f}" in readme
        assert f"{extract['tools'][tool]['groups']['all:article']['f1']:.4f}" in readme
    assert f"{extract['tools']['omniscrape']['groups']['all:product']['f1']:.3f}" in readme
    assert f"{markdown['tools']['omniscrape']['groups']['all']['leakage'] * 100:.2f}%" in readme
    assert f"{markdown['tools']['trafilatura']['groups']['all']['leakage'] * 100:.2f}%" in readme


def test_readme_cites_the_published_run():
    readme = README.read_text(encoding="utf-8")
    machine = _load("meta")["machine"]
    assert _load("meta")["run_id"] in readme
    assert f"`{machine['git_commit']}`" in readme
    assert machine["git_dirty"] is True and "git_dirty" in readme
    assert f"benchmarks/published/{PUBLISHED.name}/" in readme


def test_readme_other_tool_numbers_match_published_json():
    readme = README.read_text(encoding="utf-8")
    parse, markdown, render = _load("parse"), _load("markdown"), _load("render")
    crawl, live = _load("crawl"), _load("live")

    for tool in ("selectolax", "lxml", "parsel", "bs4-lxml", "bs4-html.parser"):
        assert f"{parse['tools'][tool]['docs_per_sec']:.1f}" in readme, tool
    assert f"selectolax {parse['tools']['selectolax']['version']}" in readme
    assert f"lxml {parse['tools']['lxml']['version']}" in readme
    assert f"parsel {parse['tools']['parsel']['version']}" in readme
    assert f"BeautifulSoup {parse['tools']['bs4-lxml']['version']}" in readme

    for tool in ("crawl4ai", "crawl4ai-fit", "markdownify", "html2text"):
        assert f"{markdown['tools'][tool]['groups']['all']['f1']:.4f}" in readme, tool
    assert f"markdownify {markdown['tools']['markdownify']['version']}" in readme
    assert f"html2text {markdown['tools']['html2text']['version']}" in readme

    assert f"{render['tools']['crawl4ai']['pages_per_sec']:.2f}" in readme
    assert f"Crawl4AI {render['tools']['crawl4ai']['version']}" in readme

    for tool, name in (("scrapy", "Scrapy"), ("crawlee", "Crawlee")):
        c = crawl["tools"][tool]
        assert c["ok"] and f"{name} {c['version']}" in readme
        assert f"{c['pages_per_sec']:.1f} · {c['duplicate_requests']} · {c['peak_rss_mb']:.1f} MB" in readme
        for target in ("quotes", "books"):
            assert f"{live['tools'][tool]['targets'][target]['pages_per_sec']:.2f}" in readme

    # Crawl4AI's crawl worker hit the harness timeout: it must be shown as timed out, never ranked by its partial speed.
    c4 = crawl["tools"]["crawl4ai"]
    assert not c4["ok"] and c4["error"].startswith("timeout after")
    assert "| Crawl4AI " + c4.get("version", render["tools"]["crawl4ai"]["version"]) + " | timed out |" in readme
    assert f"{c4['error'].split('after ')[1].rstrip('s')} s timeout" in readme


def test_readme_has_no_stale_install_instructions():
    readme = README.read_text(encoding="utf-8")
    assert "git+https" not in readme
    assert "pip install omniscrape" not in readme
    assert 'omniscrape[' not in readme
    # PyPI rejected "omni-scrape" as too similar to the existing "omniscrape"; the name is "omni-scraper".
    import re

    assert re.search(r"omni-scrape(?!r)", readme) is None


# ------------------------------------------------------------------ release metadata stays consistent
def test_version_is_the_same_everywhere_and_documented():
    import json
    import re

    version = re.search(r'__version__ = "(.+?)"', (ROOT / "src/omniscrape/_version.py").read_text()).group(1)
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"] == version
    assert re.search(rf"^version: {re.escape(version)}$", (ROOT / "CITATION.cff").read_text(), re.M)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", changelog, re.M)
    assert f"[{version}]: https://github.com/loganathan-ai-dev/Omni-Scrape/releases/tag/v{version}" in changelog
    assert (ROOT / "docs" / f"RELEASE_NOTES_{version}.md").exists()   # the Release workflow uses it as the notes


# ------------------------------------------------------------------ policy: a block is never answered with stealth
# Documentation must not advertise automatic stealth escalation or tell readers to "retry with allow_stealth": a block is the
# site's access decision and the stealth tier is an explicit caller choice. The only places allowed to name the removed behaviour
# are the entries that announce its removal; each exception is a (file, text of the line) pair.
_POLICY_PHRASES = ("stealth escalation", "retry with allow_stealth")
_POLICY_EXCEPTIONS = [
    ("CHANGELOG.md", "**MCP error messages name a legitimate action instead of"),          # the breaking-change entry quoting the old hint
    ("docs/RELEASE_NOTES_0.3.0.md", "(breaking change: no stealth escalation)"),           # the heading of the removal notes
    ("docs/RELEASE_NOTES_0.3.0.md", 'instead of "retry with allow_stealth"'),               # the line saying the old hint is gone
]


def _policy_files():
    files = [ROOT / "README.md", ROOT / "CHANGELOG.md"]
    for folder in ("docs", "wiki", ".agents"):
        files += sorted((ROOT / folder).rglob("*.md"))
    return [f for f in files if f.exists()]


def test_no_document_advertises_stealth_escalation_or_retrying_with_allow_stealth():
    offenders = []
    for path in _policy_files():
        rel = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            low = " ".join(line.lower().split())
            if any(p in low for p in _POLICY_PHRASES) and not any(rel == f and text.lower() in low for f, text in _POLICY_EXCEPTIONS):
                offenders.append(f"{rel}:{number}: {line.strip()[:100]}")
    assert offenders == []


def test_the_skill_description_does_not_promise_stealth_escalation_and_the_policy_exceptions_still_exist():
    description = next(line for line in (ROOT / ".agents/skills/omniscrape/SKILL.md").read_text(encoding="utf-8").splitlines()
                       if line.startswith("description:"))
    assert "stealth" not in description.lower()
    for rel, text in _POLICY_EXCEPTIONS:       # a stale exception would silently widen the allowance
        content = " ".join((ROOT / rel).read_text(encoding="utf-8").lower().split())
        assert text.lower() in content, (rel, text)
