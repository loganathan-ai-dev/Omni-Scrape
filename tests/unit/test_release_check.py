"""scripts/release_check.py: each check fails when its file is wrong and passes when it is right."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "release_check.py"

pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="needs a git checkout")

VERSION = "1.2.3"
URL = "https://github.com/loganathan-ai-dev/Omni-Scrape"


def _load():
    spec = importlib.util.spec_from_file_location("release_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rc = _load() if SCRIPT.exists() else None

FILES = {
    "src/omniscrape/_version.py": f'"""v."""\n\n__version__ = "{VERSION}"\n',
    "CITATION.cff": f"cff-version: 1.2.0\ntitle: X\nversion: {VERSION}\ndate-released: 2026-12-21\n",
    ".claude-plugin/plugin.json": json.dumps({"name": "omniscrape", "version": VERSION}),
    ".agents/skills/omniscrape/references/api_cheatsheet.md":
        f"# Cheatsheet\n\nParameter reference (omni-scraper {VERSION}). Install name `omni-scraper`.\n",
    ".claude/skills/omniscrape/references/api_cheatsheet.md":
        f"# Cheatsheet\n\nParameter reference (omni-scraper {VERSION}). Install name `omni-scraper`.\n",
    "wiki/Home.md": f"Pin the version: `omni-scraper=={VERSION}`.\n",
    "CHANGELOG.md": (
        "# Changelog\n\n## [Unreleased]\n\n"
        f"## [{VERSION}] - 2026-12-21\n\n### Added\n- x\n\n## [1.2.2] - 2026-12-01\n\n- y\n\n"
        f"[Unreleased]: {URL}/compare/v{VERSION}...HEAD\n"
        f"[{VERSION}]: {URL}/compare/v1.2.2...v{VERSION}\n"
        f"[1.2.2]: {URL}/releases/tag/v1.2.2\n"
    ),
    f"docs/RELEASE_NOTES_{VERSION}.md": f"## OmniScrape {VERSION}\n\nNotes.\n",
    "pyproject.toml": (
        '[project]\nname = "x"\ndynamic = ["version"]\n\n'
        '[tool.hatch.version]\npath = "src/omniscrape/_version.py"\n'
    ),
}


def write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    for rel, text in FILES.items():
        write(tmp_path, rel, text)
    return tmp_path


def problems(repo, tag=None):
    return rc.run_checks(repo, tag)[1]


def test_a_consistent_fake_repo_passes(repo):
    version, found = rc.run_checks(repo)
    assert (version, found) == (VERSION, [])
    assert problems(repo, tag=f"v{VERSION}") == []


def test_read_version(repo):
    assert rc.read_version(repo) == VERSION
    (repo / "src/omniscrape/_version.py").unlink()
    version, found = rc.run_checks(repo)
    assert version is None and "cannot find __version__" in found[0]


def test_version_must_be_x_y_z(repo):
    write(repo, "src/omniscrape/_version.py", '__version__ = "1.2"\n')
    assert any("not X.Y.Z" in p for p in problems(repo))


@pytest.mark.parametrize("rel,text,needle", [
    ("CITATION.cff", "version: 1.2.2\ndate-released: 2026-12-21\n", "CITATION.cff: version is 1.2.2"),
    ("CITATION.cff", f"version: {VERSION}\n", "date-released"),
    (".claude-plugin/plugin.json", json.dumps({"version": "1.2.2"}), "plugin.json: version is '1.2.2'"),
    (".claude-plugin/plugin.json", "{not json", "not valid JSON"),
    (".agents/skills/omniscrape/references/api_cheatsheet.md", "# T\n\nParameter reference (omni-scraper 1.2.2).\n",
     ".agents/skills/omniscrape/references/api_cheatsheet.md: line 3 says omni-scraper 1.2.2"),
    (".claude/skills/omniscrape/references/api_cheatsheet.md", "# T\n\nno version here\n",
     ".claude/skills/omniscrape/references/api_cheatsheet.md: line 3 has no"),
    ("wiki/Home.md", "Pin `omni-scraper==1.2.2`.\n", "wiki/Home.md: pins omni-scraper==1.2.2"),
    ("wiki/Home.md", "no pin here\n", "no 'omni-scraper==X.Y.Z' pin"),
    (f"docs/RELEASE_NOTES_{VERSION}.md", "## OmniScrape 1.2.2\n", "does not name 1.2.3"),
    (f"docs/RELEASE_NOTES_{VERSION}.md", "no heading\n", "no heading found"),
    ("pyproject.toml", '[project]\nname = "x"\nversion = "1.2.3"\n', "must not set 'version'"),
    ("pyproject.toml", '[project]\nname = "x"\ndynamic = ["version"]\n[tool.hatch.version]\npath = "other.py"\n',
     "[tool.hatch.version] path"),
])
def test_each_file_check_fails_when_its_file_is_wrong(repo, rel, text, needle):
    write(repo, rel, text)
    found = problems(repo)
    assert any(needle in p for p in found), found


@pytest.mark.parametrize("rel", [
    "CITATION.cff", ".claude-plugin/plugin.json", ".claude/skills/omniscrape/references/api_cheatsheet.md",
    "wiki/Home.md", "CHANGELOG.md", f"docs/RELEASE_NOTES_{VERSION}.md", "pyproject.toml",
])
def test_a_missing_file_is_reported(repo, rel):
    (repo / rel).unlink()
    found = problems(repo)
    assert any(p.startswith(rel) and "missing" in p for p in found), found


def test_changelog_needs_a_dated_heading_for_the_version(repo):
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    write(repo, "CHANGELOG.md", text.replace(f"## [{VERSION}] - 2026-12-21", f"## [{VERSION}]"))
    assert any(f"no '## [{VERSION}] - YYYY-MM-DD' heading" in p for p in problems(repo))
    write(repo, "CHANGELOG.md", text.replace(f"## [{VERSION}] - 2026-12-21", "## [Unreleased]\n\n## [1.2.2] - 2026-12-21"))
    assert any(f"no '## [{VERSION}]" in p for p in problems(repo))


def test_changelog_needs_unreleased_above_the_version(repo):
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    write(repo, "CHANGELOG.md", text.replace("## [Unreleased]\n\n", ""))
    assert any("no '## [Unreleased]' heading" in p for p in problems(repo))
    swapped = text.replace("## [Unreleased]\n\n", "").replace("## [1.2.2]", "## [Unreleased]\n\n## [1.2.2]")
    write(repo, "CHANGELOG.md", swapped)
    assert any("must be above" in p for p in problems(repo))


def test_changelog_link_lines_must_point_at_the_version(repo):
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    write(repo, "CHANGELOG.md", text.replace("compare/v1.2.3...HEAD", "compare/v1.2.2...HEAD"))
    assert any("link '[Unreleased]:'" in p for p in problems(repo))
    write(repo, "CHANGELOG.md", text.replace(f"{URL}/compare/v1.2.2...v{VERSION}", f"{URL}/releases/tag/v1.2.2"))
    assert any(f"link '[{VERSION}]:'" in p for p in problems(repo))
    write(repo, "CHANGELOG.md", text.replace(f"{URL}/compare/v1.2.2...v{VERSION}", f"{URL}/releases/tag/v{VERSION}"))
    assert problems(repo) == []                                     # the releases/tag form is accepted too
    write(repo, "CHANGELOG.md", text.replace(f"[{VERSION}]: {URL}/compare/v1.2.2...v{VERSION}\n", ""))
    assert any(f"link '[{VERSION}]:'" in p for p in problems(repo))


def test_tag_must_equal_v_version(repo):
    assert any("does not match the package version" in p for p in problems(repo, tag="v1.2.4"))
    assert any("does not match" in p for p in problems(repo, tag="1.2.3"))
    assert problems(repo, tag="v1.2.3") == []


def test_main_exit_codes_and_streams(capsys, monkeypatch):
    monkeypatch.setattr(rc, "run_checks", lambda root=None, tag=None: ("1.2.3", []))
    assert rc.main(["--tag", "v1.2.3"]) == 0
    out = capsys.readouterr()
    assert "release check OK: version 1.2.3, tag v1.2.3" in out.out and out.err == ""
    monkeypatch.setattr(rc, "run_checks", lambda root=None, tag=None: ("1.2.3", ["a is wrong", "b is wrong"]))
    assert rc.main([]) == 1
    out = capsys.readouterr()
    assert out.out == "" and "2 problems" in out.err and "- a is wrong" in out.err


def test_the_real_repository_passes():
    version, found = rc.run_checks(ROOT)
    assert found == [], found
    assert rc.run_checks(ROOT, f"v{version}")[1] == []
