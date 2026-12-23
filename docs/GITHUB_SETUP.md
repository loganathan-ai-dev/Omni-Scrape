# GitHub and PyPI setup checklist

Things only you can do in the GitHub and PyPI web UIs. Everything else is already in the repository.

## 1. Repository "About" box

Repository page → the gear icon next to **About**.

- **Description**

  > Adaptive web scraping for Python: tiered HTTP/browser/stealth fetching, self-healing selectors, zero-config product & article extraction, LLM-ready Markdown, resumable crawling and an MCP server.

- **Website**: `https://github.com/loganathan-ai-dev/Omni-Scrape/wiki` (or the PyPI URL)
- **Topics**: `web-scraping` `python` `scraper` `crawler` `playwright` `mcp-server` `llm` `markdown` `adaptive-scraping` `asyncio` `claude-code`
- Tick **Releases** and **Packages** in the sidebar options if they are not already shown.

## 2. Social preview image

Settings → General → **Social preview** → upload `docs/assets/social-preview.png` (1280×640).

## 3. Wiki

The wiki repository does not exist until a first page is created.

1. Repository → **Wiki** tab → **Create the first page** → save any text.
2. `git clone https://github.com/loganathan-ai-dev/Omni-Scrape.wiki.git`
3. Copy the contents of this repository's `wiki/` folder into the clone, then `git add -A && git commit -m "Add wiki" && git push`.

Details are in [`wiki/README.md`](../wiki/README.md).

## 4. Discussions (optional)

Settings → General → Features → **Discussions**. The issue chooser already links to it.

## 5. PyPI: publish `omni-scraper`

The name `omniscrape` is taken on PyPI by an unrelated project, and PyPI rejects `omni-scrape` as "too similar"
to it (its check ignores `-`, `_` and `.`); this package is **`omni-scraper`**.

Releases use PyPI **Trusted Publishing** (no API tokens stored in GitHub).

1. Create an account on <https://pypi.org> and enable two-factor authentication.
2. The project already exists on PyPI (0.1.0 and 0.2.0 were published through `release.yml` with environment `pypi`), so the
   trusted publisher is already configured. Verify it: PyPI → project `omni-scraper` → Settings → Publishing → a GitHub
   publisher with owner `loganathan-ai-dev`, repository `Omni-Scrape`, workflow `release.yml`, environment `pypi`.

   *First-time instructions, only for a brand-new project that does not exist on PyPI yet:* open
   <https://pypi.org/manage/account/publishing/> → *Add a new pending publisher* (GitHub) with:
   - PyPI project name: `omni-scraper`
   - Owner: `loganathan-ai-dev`, Repository: `Omni-Scrape`
   - Workflow name: `release.yml`
   - Environment name: `pypi`
3. GitHub → Settings → Environments → `pypi` → tick **Required reviewers** and add yourself, so a pushed tag waits for
   your approval before publishing. (The environment is created automatically on the first release run; creating it
   first lets you set the reviewer before that run.)
4. TestPyPI (to try `dev` before a release): create a separate <https://test.pypi.org> account (it does not share the
   pypi.org login) with two-factor authentication. Then open <https://test.pypi.org/manage/account/publishing/> → *Add a new
   pending publisher* (GitHub) with project `omni-scraper`, owner `loganathan-ai-dev`, repository `Omni-Scrape`, workflow
   `release.yml`, environment `testpypi`. The routine is in [RELEASING.md](RELEASING.md), section 3.
5. Protect `main` and the `v*` tags (section 7), then release with the routine in [RELEASING.md](RELEASING.md):
   pull request `dev` → `main`, tag the merge commit, push the tag.

   ```bash
   git tag v<version>        # for example v1.4.0: must equal src/omniscrape/_version.py
   git push origin v<version>
   ```

   The **Release** workflow checks that the tagged commit is on `main`, that `scripts/release_check.py` passes for the
   tag and that CI succeeded for that commit; then it builds, publishes to PyPI (after your approval, if the `pypi`
   environment requires one) and creates the GitHub Release from `docs/RELEASE_NOTES_<version>.md`.
6. Verify in a clean environment: `pip install omni-scraper && omniscrape --version`.

Trying `dev`: Actions → **Release** → *Run workflow* → branch `dev`, target `testpypi`. Target `pypi` can only be run from `main`.

## 6. Branches and Dependabot

- CI runs on pushes and pull requests to `main` and `dev`. Work happens on `dev`; `main` only receives merge commits
  from `dev` (see [RELEASING.md](RELEASING.md)).
- Dependabot (`.github/dependabot.yml`) targets `dev`, weekly, and groups updates into one pull request per ecosystem
  (GitHub Actions, pip). Review and merge those into `dev` like any other change; they reach `main` with the next
  release PR.

## 7. Branch protection and tag protection

Settings → Branches → **Add branch ruleset** / *Add classic branch protection rule* (either works; the settings below
are the same). Do this after the first CI run, so GitHub offers the check names in the search box.

### `main` (strict)

- **Require a pull request before merging** (approvals: 0 if you are the only maintainer, 1 otherwise).
- **Require status checks to pass before merging**, and **Require branches to be up to date before merging**. Add exactly
  these checks (the job names in `.github/workflows/ci.yml`):
  - `Lint`
  - `Test (ubuntu-latest, py3.11)`
  - `Test (ubuntu-latest, py3.12)`
  - `Test (ubuntu-latest, py3.13)`
  - `Test (windows-latest, py3.12)`
  - `Extras install together`
  - `Build and smoke-test`
- **Block force pushes** and **restrict deletions**.
- Allow only **merge commits** for pull requests (Settings → General → Pull Requests: untick squash and rebase merging if
  you never use them): the release tag must point at a commit that is reachable from `main`.
- Do **not** enable *Require linear history*: it forbids the merge commit that `dev` → `main` needs.

### `dev` (lighter)

- **Require status checks**: at least `Lint` and the four `Test (...)` checks (add the other two if you want them to
  gate every merge).
- **Block force pushes** and **restrict deletions**. No pull request is required, so you can push directly.

### Release tags

Settings → Rules → **Rulesets** → New tag ruleset, target pattern `v*` (older repositories: Settings → Tags →
*Protected tags*, pattern `v*`):

- Restrict **creation**, **update** and **deletion** to the maintainers (put yourself on the bypass list).
  A `v*` tag push starts the Release workflow, so whoever can create one can start a release.

### Environments

Settings → Environments:

- `pypi`: **Required reviewers** (yourself). Optionally restrict **Deployment branches and tags** to the `v*` tag
  pattern and `main`.
- `testpypi`: no reviewer needed; optionally the same restriction.

### Actions permissions

Settings → Actions → General → Workflow permissions: **Read repository contents** (the workflows ask for more only where
they need it: `id-token: write` on the publish jobs, `contents: write` for the GitHub Release step, `actions: read`
for the CI gate). No secrets are needed: publishing uses PyPI trusted publishing.
