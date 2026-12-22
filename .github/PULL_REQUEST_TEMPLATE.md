## Summary

<!-- Briefly describe what this PR changes and why. -->

## Changes

- 

## Verification

- [ ] `ruff check .` and `python -m pytest -v` pass locally
- [ ] Added or updated unit/integration tests for new behavior
- [ ] Updated documentation (`README.md` or `docs/`) if public APIs or defaults changed
- [ ] Added a CHANGELOG entry under `[Unreleased]` for user-visible changes
- [ ] If skills changed: ran `python scripts/sync_skills.py`
- [ ] Confirmed no temporary outputs or unrelated corpus files are included

## Release PRs (dev -> main)

Only for a pull request that releases a version; see [docs/RELEASING.md](https://github.com/loganathan-ai-dev/Omni-Scrape/blob/main/docs/RELEASING.md).

- [ ] Version bumped everywhere and `python scripts/release_check.py` prints OK
- [ ] `CHANGELOG.md` has a `## [X.Y.Z] - YYYY-MM-DD` heading with an empty `## [Unreleased]` above it
- [ ] `docs/RELEASE_NOTES_X.Y.Z.md` exists and starts with `## OmniScrape X.Y.Z`
- [ ] CI is green: Lint, Test (all four), Extras install together, Build and smoke-test
- [ ] Merge with a **merge commit** (not squash or rebase), then tag the merge commit on `main`
