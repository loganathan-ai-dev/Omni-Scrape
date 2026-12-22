# Releasing OmniScrape

How a version gets from `dev` to PyPI. One-time web-UI setup (trusted publisher, branch protection, environments) is in
[GITHUB_SETUP.md](GITHUB_SETUP.md); this page is the routine.

```text
dev  --(pull request, merge commit)-->  main  --(tag vX.Y.Z on the merge commit)-->  Release workflow  -->  PyPI + GitHub Release
```

Nothing here is automatic: a person bumps the version, opens the PR, merges it and pushes the tag.

## 1. Bump the version (on `dev`)

`src/omniscrape/_version.py` is the single source (`pyproject.toml` reads it). Change these together:

| File | What |
|---|---|
| `src/omniscrape/_version.py` | `__version__ = "X.Y.Z"` |
| `CITATION.cff` | `version:` and `date-released:` (`YYYY-MM-DD`) |
| `.claude-plugin/plugin.json` | `"version"` |
| `.agents/skills/omniscrape/references/api_cheatsheet.md` | line 3, `(omni-scraper X.Y.Z)`; then run `python scripts/sync_skills.py` to refresh the `.claude/` copy |
| `wiki/Home.md` | the `omni-scraper==X.Y.Z` pin |
| `CHANGELOG.md` | rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`, add a fresh empty `## [Unreleased]` above it, and update the link lines at the bottom (`[Unreleased]: .../compare/vX.Y.Z...HEAD`, `[X.Y.Z]: .../releases/tag/vX.Y.Z`) |
| `docs/RELEASE_NOTES_X.Y.Z.md` | new file; first heading `## OmniScrape X.Y.Z`. The Release workflow publishes it as the GitHub release notes |

Do not edit historical mentions (older release notes, the benchmark provenance text). You do not have to remember the list:

```bash
python scripts/release_check.py
```

prints every file that disagrees with `_version.py` and exits 1; it prints `release check OK: version X.Y.Z` when all is well.

## 2. Pre-flight (local)

Run from the repository root in a virtual environment with `pip install -e ".[dev,browser,mcp,storage,fast]"` and
`playwright install chromium`.

```bash
ruff check .
python -m pytest
mypy                                   # advisory: only make sure you add no new errors
python scripts/sync_skills.py --check
python scripts/release_check.py

# build into a scratch folder, never into dist/
TMP="$(mktemp -d)"
python -m build --outdir "$TMP"
twine check "$TMP"/*
```

```powershell
ruff check .
python -m pytest
mypy
python scripts/sync_skills.py --check
python scripts/release_check.py

$tmp = Join-Path $env:TEMP "omniscrape-release-build"
python -m build --outdir $tmp
twine check (Get-ChildItem $tmp).FullName
```

Optionally install the wheel into a clean venv and run `omniscrape --version` (the CI build job does the same).
Check `git status`: no scratch output, no `enhancement checks/`, no state files (see the "never commit" list below).

## 3. Open the pull request `dev` -> `main`

First `git fetch`. If `origin/main` has commits that `dev` lacks (it did at the last check: the PR #22 merge commit, whose tree
is identical to `dev`'s), bring them in with `git merge --ff-only origin/main` before opening the PR, so `dev` stays an
ancestor of `main`; if the fast-forward is refused, `dev` and `main` have diverged: stop and look at it.

```bash
git fetch
git merge --ff-only origin/main       # only if origin/main is ahead of dev
git push origin dev                   # if not pushed yet
gh pr create --base main --head dev --title "Release X.Y.Z" --body-file docs/RELEASE_NOTES_X.Y.Z.md
```

(or use the GitHub web UI.) Fill in the "Release PRs (dev -> main)" checklist of the pull-request template.
CI runs on the PR; the required checks are listed below. Wait for all of them to be green.

**Merge with a merge commit** ("Create a merge commit", as in #21), not squash or rebase. The tag must point at a commit that
is on `main`, and `dev` must stay an ancestor of `main` so the next `dev` -> `main` PR has no spurious conflicts.

## 4. Tag the merge commit on `main`

Before the first tag of a release, check that the `pypi` environment (GitHub -> Settings -> Environments -> `pypi`) lists
you as a **required reviewer**; it had none at the last check, so a pushed tag would publish without any approval
(GITHUB_SETUP.md section 5, step 3).

**Do not push the old `v0.1.0` or `v0.2.0` tags.** They would trigger the Release workflow at old commits. The only tag that
exists is `New_release`, which carries 0.2.0 (the CHANGELOG `[0.2.0]` link points at it). The first new tag is the version
being released now.

```bash
git switch main
git pull
git log -1 --oneline                  # the merge commit you just made
git tag vX.Y.Z
git push origin vX.Y.Z
```

```powershell
git switch main
git pull
git log -1 --oneline
git tag vX.Y.Z
git push origin vX.Y.Z
```

Wait until CI has finished on that `main` commit before pushing the tag (the Release workflow refuses a commit with no
successful CI run). Then switch back: `git switch dev` and `git merge main` if `main` has commits `dev` does not.

## 5. Watch the release

GitHub -> Actions -> **Release**:

1. **Build and verify**: the gates below, then `python -m build` and `twine check`.
2. **Publish to PyPI**: uses trusted publishing (no token). If the `pypi` environment has a required reviewer, the job
   waits: open the run and click **Review deployments** -> `pypi` -> **Approve and deploy**.
3. **Create GitHub release**: attaches the wheel and sdist and uses `docs/RELEASE_NOTES_X.Y.Z.md` as the notes. This job
   ran for the first time with 0.3.0 (earlier versions had no such job), so after tagging open the repository's **Releases**
   page and check that the release exists, has both files attached and shows the notes correctly.

Rehearsal (optional): Actions -> Release -> **Run workflow** -> target `testpypi` (needs the TestPyPI publisher). A manual
run with target `pypi` only works from the `main` branch.

## 6. Verify

```bash
python -m venv /tmp/verify && /tmp/verify/bin/pip install omni-scraper==X.Y.Z
/tmp/verify/bin/omniscrape --version
/tmp/verify/bin/python -c "import omniscrape; print(omniscrape.__version__)"
```

```powershell
python -m venv $env:TEMP\verify
& "$env:TEMP\verify\Scripts\pip" install omni-scraper==X.Y.Z
& "$env:TEMP\verify\Scripts\omniscrape" --version
& "$env:TEMP\verify\Scripts\python" -c "import omniscrape; print(omniscrape.__version__)"
```

PyPI can take a minute to show a new release (add `--no-cache-dir` if pip says it cannot find it). Also check
<https://pypi.org/project/omni-scraper/> and the GitHub release page. The `wiki/` folder is published separately
(see GITHUB_SETUP.md, section 3): copy the changed pages to the wiki repository.

## Required status checks

These are the job names in `.github/workflows/ci.yml`; use exactly these as required checks on `main`
(GITHUB_SETUP.md, "Branch protection"):

| Check name | What it does |
|---|---|
| `Lint` | `ruff check .`, `scripts/sync_skills.py --check`, `scripts/release_check.py`, mypy (advisory, never fails the job) |
| `Test (ubuntu-latest, py3.11)` | full test suite with Chromium and patchright installed |
| `Test (ubuntu-latest, py3.12)` | same |
| `Test (ubuntu-latest, py3.13)` | same |
| `Test (windows-latest, py3.12)` | same, on Windows |
| `Extras install together` | `pip install ".[all]"` then `pip check`: a dependency conflict between extras fails |
| `Build and smoke-test` | builds sdist and wheel, `twine check`, sdist contains only library sources and `py.typed`, wheel installs in a clean venv and reports its version |

`camoufox` (`stealth-firefox`) is intentionally not in `[all]` (it pins an older Playwright), so it is not covered by
`Extras install together`.

## What each gate checks and what to do when it fails

| Gate | Where | Fails when | Fix |
|---|---|---|---|
| `release_check.py` (Lint) | CI | a file disagrees with `_version.py`, the CHANGELOG has no dated `[X.Y.Z]` heading or no `[Unreleased]` above it, a link line is wrong, `docs/RELEASE_NOTES_X.Y.Z.md` is missing or does not name the version | read the printed list and fix those files (section 1) |
| Skills in sync (Lint) | CI | `.claude/skills/omniscrape` differs from `.agents/skills/omniscrape` | `python scripts/sync_skills.py` |
| Extras install together | CI | two extras need incompatible versions | adjust the bounds in `pyproject.toml` (the pip output names the conflict) |
| sdist check (Build) | CI | the sdist contains `benchmarks/`, `tests/`, `docs/`, `.claude/`, `.agents/` or `.github/`, or lacks `py.typed` | fix `[tool.hatch.build.targets.sdist]` in `pyproject.toml` |
| Tag commit must be on main | Release | the tagged commit is not an ancestor of `origin/main` (tagged on `dev`, or the PR was squash-merged) | delete the tag (below), merge `dev` into `main` with a merge commit, tag the merge commit |
| Release metadata is consistent with the tag | Release | the tag is not `v<version>` or any `release_check.py` problem | delete the tag, fix on `dev`, go through the PR again, re-tag |
| CI must have passed for this commit | Release | no successful `CI` run exists for the tagged commit (still running, failed, or never ran) | wait for or fix CI on `main`, then re-run the failed Release run (Actions -> Re-run jobs) |
| Publishing to PyPI by hand is only allowed from main | Release | *Run workflow* with target `pypi` from a branch other than `main` | choose `main`, or use `testpypi` |
| Publish to PyPI | Release | trusted publisher not configured, environment name mismatch, or approval rejected | GITHUB_SETUP.md section 5; re-run the job once fixed |

Deleting a tag that has **not** published anything (the Release run failed before **Publish to PyPI**):

```bash
git push origin --delete vX.Y.Z
git tag -d vX.Y.Z
```

## Rollback

PyPI never lets a version number be reused, even after a deletion. If a bad build was published:

1. **Yank** it: PyPI -> project `omni-scraper` -> Manage -> the release -> *Yank*. Yanked releases stay installable by
   an exact pin but are skipped by `pip install omni-scraper`.
2. Fix on `dev`, bump to the next patch (`X.Y.Z+1`), and release it with this same flow.
3. Mark the GitHub release as a pre-release or edit its notes to point to the fixed version (do not delete the tag of a
   published version).

If PyPI published but **Create GitHub release** failed, re-run that job from the Actions page; the release can also be
made by hand with `gh release create vX.Y.Z dist/* --notes-file docs/RELEASE_NOTES_X.Y.Z.md`.

## Never commit

- `enhancement checks/` (private manual-test notes)
- session state files (`state.json`, `*.state.json`, `*.session.json`): they hold login cookies
- `.env`, `.env.*`, API keys, PyPI tokens (the release uses trusted publishing: there is no token to store)
- `dist/`, `build/`, `*.egg-info/`, virtual environments, `__pycache__/`
- `benchmarks/results/`, `benchmarks/.envs/`, local databases and logs (`*.db`, `*.duckdb`, `*.jsonl`, `*.log`, `.omniscrape/`)
- scratch output of any kind: check `git status` before every commit

Do not hand-edit `benchmarks/published/`: the benchmark numbers in the README must match those JSON files.
