"""Repository-consistency checks: skills in sync, manifests valid, README numbers match published data.

These read files outside ``src/``, so they only run from a git checkout (the sdist ships no tests).
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PUBLISHED = ROOT / "benchmarks" / "published" / "2026-12-22-release-0.3.0"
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
# the rows of the main table: label -> the score in scoreboard.json
MAIN_TABLE = {
    "Parsing, pages per second": "parse: documents per second",
    "Parsing, peak memory": "parse: peak memory",
    "Self-healing selectors, recovered (1,377 broken)": "self-healing: broken selectors recovered",
    "Self-healing, wrong element returned": "self-healing: wrong element returned",
    "Self-healing, time per page": "self-healing: ms per changed page",
    "Self-healing, peak memory": "self-healing: peak memory",
    "Main-content Markdown, F1": "markdown: main-content F1",
    "Main-content Markdown, boilerplate left in": "markdown: boilerplate leakage",
    "Markdown, time per page": "markdown: ms per page",
    "Markdown, peak memory": "markdown: peak memory",
    "JavaScript rendering, pages per second": "JavaScript render: pages per second",
    "JavaScript rendering, peak memory": "render: peak memory",
    "Crawl with start-up, pages per second": "crawl, cold start: pages per second",
    "Crawl at steady speed, pages per second": "crawl, steady: pages per second",
    "Crawl, duplicate requests": "crawl: duplicate requests",
    "Crawl of 3,000 pages, peak memory": "crawl, large: peak memory",
    "Four sites, one slow: total time": "multi-site: total time",
    "Four sites, one slow: fast sites done after": "multi-site: fast sites finished after",
    "Crawl of a JavaScript site, time": "JavaScript crawl: time",
    "Crawl of a JavaScript site, peak memory": "JavaScript crawl: peak memory",
    "Killed and resumed, pages fetched twice": "resume after a kill: pages fetched twice",
    "Crawl through 10 proxies (3 dead), time": "proxies: time",
    "Pages needed to find 20 on one topic": "focused crawl: pages to find 20 relevant",
}
BENCHMARK_PAGES = [README, ROOT / "wiki" / "Benchmarks.md"]


def _same(cell: str, value: float) -> bool:
    """``cell`` shows ``value``, rounded to the digits it has (a percentage is a share)."""
    number = re.search(r"[\d,]+(?:\.\d+)?", cell).group().replace(",", "")
    digits = len(number.partition(".")[2])
    return abs(float(number) - value * (100 if "%" in cell else 1)) <= 0.51 * 10**-digits


@pytest.mark.parametrize("page", BENCHMARK_PAGES, ids=lambda p: p.name)
def test_the_main_benchmark_table_matches_the_scoreboard(page):
    text = page.read_text(encoding="utf-8")
    board = _load("scoreboard")
    rows = {(r["score"], r["rival"].split("-")[0]): r for r in board["rows"]}
    seen = set()
    for label, score in MAIN_TABLE.items():
        found = re.findall(rf"^\| {re.escape(label)} \| (.+?) \| (.+?) \| (.+?) \|$", text, re.M)
        assert len(found) == 1, label
        ours, *theirs = found[0]
        results = [rows[score, "scrapling"], rows[score, "crawl4ai"]]
        assert _same(ours, results[0]["ours"]), label
        for cell, row in zip(theirs, results, strict=True):
            seen.add((score, row["rival"]))
            if row["verdict"] == "not supported":
                assert cell == "not offered", label
                continue
            assert _same(cell, row["theirs"]), (label, row["rival"])
            assert cell.startswith("**") == (row["verdict"] == "lose") and cell.endswith("(tie)") == (row["verdict"] == "tie"), label
        verdicts = {r["verdict"] for r in results} - {"not supported"}
        assert ours.startswith("**") == (verdicts == {"win"}), label
    total = board["summary"]
    assert f"**{total['win']} wins, {total['tie']} ties, {total['lose']} losses**" in text
    # a loss that the table leaves out has to be named in the text
    hidden = {r["score"] for r in board["rows"] if r["verdict"] == "lose" and (r["score"], r["rival"]) not in seen}
    assert hidden <= {"focused crawl: found in the first quarter"} and "a second measure of focused crawling, which is a loss to both" in text


@pytest.mark.parametrize("page", BENCHMARK_PAGES, ids=lambda p: p.name)
def test_the_benchmark_pages_cite_the_published_runs(page):
    text = page.read_text(encoding="utf-8")
    for name in ("meta", "scoreboard"):
        run = _load(name)
        assert f"`{run['run_id']}`" in text and f"`{run['machine']['git_commit']}`" in text
        assert run["machine"]["git_dirty"] is False and run["quick"] is False
    assert f"benchmarks/published/{PUBLISHED.name}/" in text


@pytest.mark.parametrize("page", BENCHMARK_PAGES, ids=lambda p: p.name)
def test_the_other_benchmark_tables_match_the_published_json(page):
    text = page.read_text(encoding="utf-8")
    parse, markdown, extract, crawl, live, adaptive = (
        _load(n)["tools"] for n in ("parse", "markdown", "extract", "crawl", "live", "adaptive"))
    ours = f"{parse['omniscrape']['docs_per_sec']:,.1f}"
    for tool, name in (("selectolax", "selectolax {}"), ("lxml", "lxml {}"), ("parsel", "parsel {}"),
                       ("bs4-lxml", "BeautifulSoup {} + lxml"), ("bs4-html.parser", "BeautifulSoup {} + html.parser")):
        shown = name.format(parse[tool]["version"])
        assert f"| Parsing, 143 pages | Pages per second | {shown} | {parse[tool]['docs_per_sec']:,.1f} | {ours} |" in text, tool
    for tool, name in (("trafilatura", "Trafilatura {}"), ("crawl4ai", "Crawl4AI {}, raw Markdown"), ("markdownify", "markdownify {}"),
                       ("html2text", "html2text {}")):
        f1 = markdown[tool]["groups"]["all"]["f1"]
        assert f"| {name.format(markdown[tool]['version'])} | {f1:.4f} | {markdown['omniscrape']['groups']['all']['f1']:.4f} |" in text, tool
    for tool in ("scrapy", "crawlee"):
        c = crawl[tool]
        assert c["ok"] and f"{c['cold_pages_per_sec']:.1f} \u00b7 {c['steady_pages_per_sec']:.1f} \u00b7 {c['peak_rss_mb']} MB" in text, tool
    for tool in ("omniscrape", "scrapling", "scrapy", "crawlee"):
        quotes, books = (live[tool]["targets"][t]["pages_per_sec"] for t in ("quotes", "books"))
        assert f"{quotes:.2f} / {books:.2f}" in text, tool
    for tool in ("omniscrape", "trafilatura"):
        for group in ("all", "holdout", "handwritten"):
            assert f"{markdown[tool]['groups'][group]['f1']:.4f}" in text, (tool, group)
        assert f"{markdown[tool]['groups']['all']['leakage'] * 100:.2f}%" in text
        articles = [extract[tool]["groups"][g]["f1"] for g in ("all:article", "holdout:article")]
        assert f"{articles[0]:.4f} / {articles[1]:.4f}" in text, tool
    for group, result in adaptive["scrapling"]["groups"].items():
        if group.startswith("mutation:"):
            assert adaptive["omniscrape"]["groups"][group]["recovery_rate"] == 1.0
            assert f"| 100% | {result['recovery_rate'] * 100:.1f}%".removesuffix(".0%").removesuffix("%") in text, group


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
