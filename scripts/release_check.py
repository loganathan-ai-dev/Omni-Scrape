"""Check that a checkout is consistent and ready to be released. Standard library only.

    python scripts/release_check.py                 # CI lint job, before opening a release PR
    python scripts/release_check.py --tag v0.3.0    # release workflow: the pushed tag must be v<version>

The version in ``src/omniscrape/_version.py`` is the single source. The check fails (exit code 1, problems listed on
stderr) when any of these disagree with it:

* ``CITATION.cff`` (``version:``), ``.claude-plugin/plugin.json`` (``"version"``)
* line 3 of the skill cheatsheet, in both ``.agents/`` and ``.claude/`` copies (``omni-scraper X.Y.Z``)
* the ``omni-scraper==X.Y.Z`` pin in ``wiki/Home.md``
* ``CHANGELOG.md``: a ``## [X.Y.Z] - YYYY-MM-DD`` heading, a ``## [Unreleased]`` heading above it, and the
  ``[Unreleased]`` / ``[X.Y.Z]`` link lines
* ``docs/RELEASE_NOTES_X.Y.Z.md`` exists and its first heading names the version
* ``pyproject.toml`` still reads the version dynamically from ``_version.py``
* with ``--tag``: the tag equals ``v<version>``
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/loganathan-ai-dev/Omni-Scrape"
VERSION_FILE = "src/omniscrape/_version.py"
CHEATSHEETS = (
    ".agents/skills/omniscrape/references/api_cheatsheet.md",
    ".claude/skills/omniscrape/references/api_cheatsheet.md",
)
SEMVER = re.compile(r"\d+\.\d+\.\d+")


def _read(root: Path, rel: str) -> str | None:
    path = root / rel
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def read_version(root: Path = ROOT) -> str | None:
    """The version declared in ``_version.py`` (``None`` if the file or the assignment is missing)."""
    text = _read(root, VERSION_FILE)
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text or "", re.M)
    return match.group(1) if match else None


def check_version_format(version: str) -> list[str]:
    if SEMVER.fullmatch(version):
        return []
    return [f"{VERSION_FILE}: version {version!r} is not X.Y.Z"]


def check_citation(root: Path, version: str) -> list[str]:
    text = _read(root, "CITATION.cff")
    if text is None:
        return ["CITATION.cff: file is missing"]
    problems = []
    match = re.search(r"^version:\s*['\"]?([^\s'\"#]+)", text, re.M)
    if not match:
        problems.append("CITATION.cff: no 'version:' line")
    elif match.group(1) != version:
        problems.append(f"CITATION.cff: version is {match.group(1)}, expected {version}")
    if not re.search(r"^date-released:\s*['\"]?\d{4}-\d{2}-\d{2}", text, re.M):
        problems.append("CITATION.cff: 'date-released:' is missing or not YYYY-MM-DD")
    return problems


def check_plugin(root: Path, version: str) -> list[str]:
    text = _read(root, ".claude-plugin/plugin.json")
    if text is None:
        return [".claude-plugin/plugin.json: file is missing"]
    try:
        declared = json.loads(text).get("version")
    except (ValueError, AttributeError) as exc:
        return [f".claude-plugin/plugin.json: not valid JSON ({exc})"]
    if declared != version:
        return [f".claude-plugin/plugin.json: version is {declared!r}, expected {version!r}"]
    return []


def check_cheatsheets(root: Path, version: str) -> list[str]:
    problems = []
    for rel in CHEATSHEETS:
        text = _read(root, rel)
        if text is None:
            problems.append(f"{rel}: file is missing")
            continue
        lines = text.splitlines()
        line3 = lines[2] if len(lines) >= 3 else ""
        match = re.search(r"\(omni-scraper (\S+?)\)", line3)
        if not match:
            problems.append(f"{rel}: line 3 has no '(omni-scraper X.Y.Z)'")
        elif match.group(1) != version:
            problems.append(f"{rel}: line 3 says omni-scraper {match.group(1)}, expected {version}"
                            + (" (run: python scripts/sync_skills.py)" if rel.startswith(".claude") else ""))
    return problems


def check_wiki_pin(root: Path, version: str) -> list[str]:
    text = _read(root, "wiki/Home.md")
    if text is None:
        return ["wiki/Home.md: file is missing"]
    pins = re.findall(r"omni-scraper==([^\s`'\"),]+)", text)
    if not pins:
        return ["wiki/Home.md: no 'omni-scraper==X.Y.Z' pin found"]
    return [f"wiki/Home.md: pins omni-scraper=={pin}, expected {version}" for pin in sorted(set(pins)) if pin != version]


def check_changelog(root: Path, version: str) -> list[str]:
    text = _read(root, "CHANGELOG.md")
    if text is None:
        return ["CHANGELOG.md: file is missing"]
    problems = []
    lines = text.splitlines()
    heading = re.compile(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\s*$")
    released = [i for i, line in enumerate(lines) if heading.match(line)]
    unreleased = [i for i, line in enumerate(lines) if re.match(r"^## \[Unreleased\]\s*$", line)]
    if not released:
        problems.append(f"CHANGELOG.md: no '## [{version}] - YYYY-MM-DD' heading")
    if not unreleased:
        problems.append("CHANGELOG.md: no '## [Unreleased]' heading")
    elif released and unreleased[0] > released[0]:
        problems.append(f"CHANGELOG.md: '## [Unreleased]' must be above '## [{version}]'")

    links = {m.group(1): m.group(2) for m in re.finditer(r"^\[([^\]]+)\]:\s*(\S+)\s*$", text, re.M)}
    want = f"{REPO_URL}/compare/v{version}...HEAD"
    if links.get("Unreleased") != want:
        problems.append(f"CHANGELOG.md: link '[Unreleased]:' is {links.get('Unreleased')!r}, expected {want!r}")
    got = links.get(version)
    tag_url = f"{REPO_URL}/releases/tag/v{version}"
    compare = re.fullmatch(re.escape(REPO_URL) + r"/compare/v\d+\.\d+\.\d+\.\.\.v" + re.escape(version), got or "")
    if got != tag_url and not compare:
        problems.append(f"CHANGELOG.md: link '[{version}]:' is {got!r}, expected {tag_url!r} "
                        f"(or {REPO_URL}/compare/v<previous>...v{version})")
    return problems


def check_release_notes(root: Path, version: str) -> list[str]:
    rel = f"docs/RELEASE_NOTES_{version}.md"
    text = _read(root, rel)
    if text is None:
        return [f"{rel}: file is missing (the Release workflow publishes it as the GitHub release notes)"]
    first = next((line for line in text.splitlines() if line.lstrip().startswith("#")), None)
    if first is None:
        return [f"{rel}: no heading found"]
    if not re.search(rf"(?<![\w.]){re.escape(version)}(?![\w.]*\d)", first):
        return [f"{rel}: first heading {first.strip()!r} does not name {version}"]
    return []


def check_pyproject(root: Path) -> list[str]:
    text = _read(root, "pyproject.toml")
    if text is None:
        return ["pyproject.toml: file is missing"]
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [f"pyproject.toml: not valid TOML ({exc})"]
    problems = []
    project = data.get("project", {})
    if "version" in project:
        problems.append("pyproject.toml: [project] must not set 'version' (single source: _version.py)")
    if "version" not in project.get("dynamic", []):
        problems.append("pyproject.toml: [project] dynamic must contain 'version'")
    path = data.get("tool", {}).get("hatch", {}).get("version", {}).get("path")
    if path != VERSION_FILE:
        problems.append(f"pyproject.toml: [tool.hatch.version] path is {path!r}, expected {VERSION_FILE!r}")
    return problems


def check_tag(version: str, tag: str) -> list[str]:
    if tag != f"v{version}":
        return [f"tag {tag!r} does not match the package version (expected 'v{version}')"]
    return []


def run_checks(root: Path = ROOT, tag: str | None = None) -> tuple[str | None, list[str]]:
    """All problems found under ``root`` (empty list = ready) and the version they were checked against."""
    version = read_version(root)
    if version is None:
        return None, [f"{VERSION_FILE}: cannot find __version__"]
    problems = check_version_format(version)
    problems += check_citation(root, version)
    problems += check_plugin(root, version)
    problems += check_cheatsheets(root, version)
    problems += check_wiki_pin(root, version)
    problems += check_changelog(root, version)
    problems += check_release_notes(root, version)
    problems += check_pyproject(root)
    if tag is not None:
        problems += check_tag(version, tag)
    return version, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that the repository is consistent for a release.")
    parser.add_argument("--tag", help="release tag being published (for example v0.3.0); must equal v<version>")
    args = parser.parse_args(argv)
    version, problems = run_checks(ROOT, args.tag)
    if problems:
        print(f"release check FAILED ({len(problems)} problem{'s' if len(problems) != 1 else ''}):", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    suffix = f", tag {args.tag}" if args.tag else ""
    print(f"release check OK: version {version}{suffix}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
