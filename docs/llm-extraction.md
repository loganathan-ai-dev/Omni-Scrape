# LLM extraction

OmniScrape can fill a schema you define from any page using a language model, and it can have a model write
CSS selectors for your schema **once** so that later pages need no model at all. Both are optional: nothing here
runs unless you install a provider extra and call it, and `import omniscrape` never loads a model SDK.

> **Page content leaves your machine.** `extract_llm` sends the page's Markdown (and a summary of its JSON-LD,
> Microdata and OpenGraph data) to the provider you choose; `generate_schema` sends a condensed copy of the sample
> pages' DOM. Cookies, request headers, `<meta name=...>` tags (where CSRF tokens live), scripts and hidden form
> inputs are never sent; OpenGraph (`og:*`, `product:*`) values are, and link URLs in the Markdown keep their query
> strings (they are page content). Check that your provider's terms fit the pages you scrape.

## Install

| Extra | Adds | Install |
|---|---|---|
| `claude` | Native Claude adapter (`anthropic>=2.0.0,<3`) | `pip install "omni-scraper[claude]"` |
| `llm` | LiteLLM adapter for many other providers | `pip install "omni-scraper[llm]"` |

Neither extra is part of `all`: provider SDKs cost money to use and widen your supply-chain surface.

**LiteLLM supply-chain note.** Versions 1.82.7, 1.82.8 and 1.107.0 of `litellm` were compromised on PyPI in 2026.
The `llm` extra pins `litellm>=1.112.1,<2,!=1.107.0`, the newest release that was verified (published by the
project's release workflow, no `.pth` or `sitecustomize` files in the wheel) when this was written. Prefer a
hash-pinned install:

```bash
echo 'omni-scraper[llm]' > requirements.in
uv pip compile requirements.in --generate-hashes -o requirements.txt   # or: pip-compile --generate-hashes
pip install --require-hashes -r requirements.txt
```

Before moving the pin, check the new release's publisher on its PyPI file page, search
<https://osv.dev> for a `MAL-` entry, and after installing confirm there are no `.pth` or `sitecustomize` files:
`python -c "import importlib.metadata as m; print([str(f) for f in m.files('litellm') if str(f).endswith('.pth') or 'sitecustomize' in str(f)])"`
should print `[]`. OmniScrape also sets `LITELLM_LOCAL_MODEL_COST_MAP`, `LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS`,
`LITELLM_OFFLINE_MODE` and `LITELLM_MODE=PRODUCTION` before importing LiteLLM (so import fetches nothing and loads
no `.env`; your own values win) and routes LiteLLM's import output and log handlers to stderr. LiteLLM's debug
switches (`set_verbose`, `_turn_on_debug()`, `LITELLM_PRINT_STANDARD_LOGGING_PAYLOAD`) print to stdout: do not use
them with the CLI or the MCP stdio server.

## Providers and keys

```python
from omniscrape import ClaudeProvider, LiteLLMProvider, make_provider

claude = ClaudeProvider()                                    # default model claude-opus-5-5, effort "low"
claude = ClaudeProvider("claude-opus-4-8", fallbacks=None)   # pick a model; turn off server-side refusal fallbacks
other = LiteLLMProvider("openai/gpt-4o-mini")                # any LiteLLM model id (must support response schemas)
p = make_provider("litellm:ollama/llama3")                   # from a string: claude, claude:MODEL, litellm:MODEL
```

API keys are read by the SDKs from the environment (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...). OmniScrape never
takes a key as a CLI flag and never logs one. `OMNISCRAPE_LLM_MODEL` sets the default provider spec for
`make_provider()`, the CLI and the MCP server. The default Claude model is a starting point: measure on your own
pages before relying on it (see [Cost](#cost)).

`ClaudeProvider` uses structured outputs validated locally, marks the system prompt for prompt caching (that only
takes effect once the system prompt plus your `instructions` pass the model's minimum cacheable length, so expect no
cache reads with the short built-in prompts), and enables
server-side refusal fallbacks by default (they work on the Claude API and on Claude Models on Google Cloud, not on
Bedrock, Vertex or Foundry: for those pass your own `client=` and `fallbacks=None`). `LiteLLMProvider` retries
only retryable errors, leaves `drop_params` off so unsupported parameters fail loudly, and subtracts cached tokens
from input so token totals never double count.

## Fill a schema from a page: `extract_llm`

```python
from pydantic import BaseModel
from omniscrape import extract_llm, ClaudeProvider

class Mug(BaseModel):
    name: str
    price: float
    material: str

result = await extract_llm("https://shop.example/mug", Mug, provider=ClaudeProvider())
result.data            # Mug(name='...', price=9.5, material='stoneware')
result.fields_from_rules, result.fields_from_llm, result.usage, result.warnings
```

`source` is an http(s) URL, an HTML string (pass `url=` for relative links), a `FetchResult` or a `ScrapeResult`.
`extract_llm_sync` is the blocking version and `extract_llm_many(sources, schema, concurrency=4)` runs a batch with
one shared provider, cache and budget. A batch returns one result **or the exception** per source, in order, so one
refusal never discards pages you already paid for.

### Hybrid mode (default)

OmniScrape first runs its zero-config extractors. Fields they find confidently are **not** sent to the model
(it is only given them as context), and the model is skipped entirely when the rules fill your schema.
`mode="llm"` asks the model for everything. The rule mapping is deliberately conservative: only top-level fields
match, by field name, `alias` or string `validation_alias`, to these names, and only when the value is non-empty
and passes your field's own type.

| Page type | Source | Fields it can fill (accepted names) |
|---|---|---|
| any | the page | `url`, `next_page` |
| product | structured data only (JSON-LD, embedded JSON), never DOM guesses | `title`/`name`, `price`, `currency`, `brand`, `sku`, `rating`, `review_count`, `availability`, `images`, `description` |
| article | the article extractor | `author`, `published_date`, `modified_date`, `body_text`/`body`, `tags` |
| recipe | JSON-LD | `title`/`name`, `description`, `author`, `images`, `ingredients`, `instructions`, times in minutes, `servings`, `calories`, `cuisine`, `category`, `keywords`, `rating`, `review_count` |
| job (exactly one) | JSON-LD | `title`, `company`, `location`, `employment_type`, `date_posted`, `valid_through`, `salary_*`, `description` |
| event (exactly one) | JSON-LD | `title`, `description`, `start_date`, `end_date`, `location_name`, `address`, `organizer`, `price`, `currency`, `ticket_url`, `images` |

Never filled from rules: defaulted or heuristic values (`in_stock`, `remote`, an article's title and summary,
an event's status), nested models and `dict` fields. A rule value that your schema's validators reject is dropped
and the model is asked instead. A field with the same name and type but a different meaning (a 1-10 `rating` where
the page uses 1-5) would still match: use `mode="llm"` for such schemas. Schemas that use `AliasChoices` turn rules
off, with a warning.

### Failure handling

The model gets one retry: for invalid output (the validation error is fed back) or truncated output (with a larger
output limit, within the provider's ceiling). A refusal raises `LLMRefusalError` (no retry). Other errors:
`LLMOutputError` (still invalid after the retry; `details` carries the raw text and usage), `LLMBudgetError`,
`LLMProviderError` (`retryable`, `status_code`), `LLMNotInstalledError` (names the extra to install). Tokens already
spent are in `details["usage"]`.

### Budget, cache and estimates

```python
from omniscrape import LLMBudget, LLMCache
budget = LLMBudget(max_tokens=200_000, max_cost_usd=2.00, max_requests=500)
await extract_llm_many(urls, Mug, provider=p, budget=budget, cache=True)
```

* `LLMBudget` limits total tokens, cost and requests. Before every call it reserves an estimate of the input in one
  step, so concurrent calls cannot all pass the check; the overshoot is bounded by the output of calls already in
  flight. **Cost limits fail closed**: if a call came back without a price (LiteLLM often has none for new models,
  or pass `prices=` to the provider), the cost limit can no longer be enforced and further calls raise
  `LLMBudgetError`; use `max_tokens` there. Costs are only known after a call returns, so `max_cost_usd` can be
  overshot by the cost of the calls in flight (up to `concurrency` of them); size it with that in mind.
* `cache=True` (or a path, or an `LLMCache`) stores successful answers in SQLite (default
  `~/.omniscrape/llm_cache.db`, 30-day TTL). The key covers the whole prompt, your schema, the provider's model and
  settings and the prompt version. It is off by default so extracted page data is never written to disk silently.
* `estimate_llm(source, Schema, provider=...)` (and `--dry-run` on the CLI) reports what would be sent: whether
  the model is needed, which fields it would fill, an estimated input size and, for priced providers, a rough worst-case
  bound on cost. Sizes are a deterministic estimate (about 3 characters per token), not the provider's tokenizer.

## Write selectors once: `generate_schema`

For a site you scrape repeatedly, pay for the model once:

```python
from omniscrape import GeneratedSchema, extract_with, generate_schema

gen = await generate_schema([url1, url2, url3], Product, provider=ClaudeProvider())
gen.save("product.selectors.json")                       # plain JSON, no timestamps

# later, no model, no network, fingerprint healing on:
product = extract_with(GeneratedSchema.load("product.selectors.json"), html, Product, url=page_url)
```

The model sees a condensed DOM of two sample pages (scripts, secrets and generated class names removed, repeated
siblings collapsed, bounded size) and answers with selectors for each of your fields. Every selector is checked and
**validated on all sample pages** against your pydantic schema; one repair round feeds back what failed where.
Optional fields that cannot be validated are dropped with a warning. If required fields still fail,
`SchemaGenerationError` carries the report, the usage and the best attempt. `gen.selectors` is exactly what
`Selector.extract` accepts, so it also works with `omniscrape extract --schema` and the `extract_schema` MCP tool.

Healing: single-value fields and record groups store a structural fingerprint; if a selector later finds nothing,
the element is relocated by fingerprint (the result reports what was relocated). List fields and fields inside a
record are not healed: `apply` warns "schema looks stale" so you regenerate. Healing can in principle return a
plausible wrong element: validate important data, or pass `heal=False`.

Requirements and limits: server-rendered HTML (fetch JavaScript sites with a browser tier first), 2 or more sample
pages of the same kind, at most 40 fields and one level of nested models.

**Selector safety.** Selectors written by a model are untrusted. They are length-capped, must compile, may not use
`::text`/`::attr`, generated class names, the `preceding`/`following` axes, sibling searches other than
`following-sibling::name[1]`, descendant or sibling searches inside predicates, `count()`/`id()`, unions beyond a
few terms, `~`/`+` combinators, more than two structural pseudo-classes or long descendant chains. A generated
schema file may only contain `selector`/`xpath`, `type`, `attr`, `all` and nested `schema` (no `regex`, which would
run on page text), and `GeneratedSchema.load` re-checks all of it. These are static limits: lxml cannot interrupt a
running query and they do not prove a selector is cheap on every page. Treat a `gen.json` from someone else as
untrusted code, and for hostile sites run `generate_schema` (and `extract_with` on untrusted files) in a worker
process with a timeout.

## From a JSON Schema (CLI and MCP)

The CLI and MCP server take a JSON Schema file instead of a pydantic class (`json_schema_to_model` is the
converter). Supported: an object with `properties` of `string`/`number`/`integer`/`boolean`, arrays of those, one
nested object level (also as an array of objects), `enum`/`const`, `format: date|date-time`, nullable types,
`required`, `description` and common value constraints. Anything else (`$ref`, `oneOf`, deeper nesting, ...) is
rejected with a message naming the keyword and path. Property names that are not Python identifiers are renamed
internally and come back under their original names.

```bash
omniscrape extract URL --json-schema mug.json --llm claude --dry-run          # estimate only
omniscrape extract URL --json-schema mug.json --llm claude --max-cost 0.50    # data + provenance on stdout
omniscrape schema generate URL1 URL2 URL3 --json-schema mug.json --llm claude -o mug.selectors.json
omniscrape extract URL --schema mug.selectors.json                            # no model; add --json-schema to validate
```

stdout carries one JSON document (or nothing on failure); messages and tables go to stderr. Exit codes: 0 ok,
1 other error, 2 usage or schema error, 3 budget exhausted, 4 refusal, 5 invalid model output or schema generation
failed, 6 provider error, 7 SDK not installed.

MCP: set `OMNISCRAPE_MCP_LLM=1` to add the `extract_llm` and `generate_schema` tools (otherwise they do not exist).
The provider comes from `OMNISCRAPE_LLM_MODEL` and is built at startup; spending is capped for the whole server
(`OMNISCRAPE_MCP_LLM_MAX_TOKENS`, default 500000, optional `OMNISCRAPE_MCP_LLM_MAX_COST`) and per call
(`OMNISCRAPE_MCP_LLM_CALL_MAX_TOKENS`, default 60000); `OMNISCRAPE_MCP_LLM_CACHE` turns on the cache. The agent
supplies the schema and instructions, so treat it as able to spend up to those caps and to send fetched page content
to the provider. Fetching follows the same rules as the other MCP tools (see [MCP server](../wiki/MCP-Server.md)).

## Prompt-injection and privacy notes

Page text is untrusted. It is only ever placed in the user turn, inside delimiter tags whose names are neutralized
wherever they appear in page text (including element and class names); the system prompt is a fixed constant and
outputs are constrained to your schema. A hostile page can still make the model return wrong *values*: validate
data that matters. Model output is never executed; selectors are only evaluated by lxml.

## Cost

Cost depends on the model, page size and how much the rules already find, so no per-page figure is published here
yet. Use `--dry-run` / `estimate_llm` for a rough worst-case estimate on your own pages (it ignores prompt-cache
pricing and fallback re-runs), `LLMResult.usage` after a run, and
`LLMBudget` to cap spending. `generate_schema` is a one-off cost per site; `extract_with` afterwards is free.
