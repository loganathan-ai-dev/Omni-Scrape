# Monitoring API

A read-only HTTP view of what [monitoring](fetching-and-stealth.md#monitoring-and-recovery-advice) recorded: which sites
block or rate limit you, which defense was recognised, and the legitimate next step. It makes no requests to any site.

```bash
pip install "omni-scraper[api]"
omniscrape crawl https://books.toscrape.com/ --max-pages 20 --db defense.db   # or OmniClient(monitor=...)
omniscrape serve --db defense.db                                              # http://127.0.0.1:8765
```

The server can run before, during and after the processes that write. It opens the database read-only for each request and
never creates, changes or prunes the database file.

SQLite keeps two side files, `-wal` and `-shm`, next to a database that is being written:

- When neither `-wal` nor `-journal` is there (no writer is running), the server creates no file at all, and the folder
  may be read-only.
- While a writer is running, or after one left a `-wal` behind, the server reads through the side files. It may create a
  missing `-shm` (and an empty `-wal`), so the folder must be writable; if it is not, `last_error` can be
  `SQLITE_CANTOPEN`. A writer that stops during a request may leave the two files in place.

## Access

- By default only this computer can connect, and no token is needed. Any local program can then read the results.
- Set `OMNISCRAPE_API_TOKEN` to require `Authorization: Bearer <token>` on every request.
- A `--host` other than loopback needs the token, or the server does not start.
- Requests are answered only for the `Host` names `localhost`, `127.0.0.1`, `::1`, the `--host` value and each
  `--allow-host`. This stops a web page from reading the API through DNS rebinding. With `--host 0.0.0.0`, add
  `--allow-host` with the address or name that clients use.
- The server speaks plain HTTP. Across a network, put a TLS reverse proxy in front of it and pass `--allow-host` with the
  public name; otherwise the token travels unencrypted.
- Only `GET`. No CORS headers, so a browser page on another origin cannot read the answers. No `/docs` or `/openapi.json`.

Answers hold host names, but no page URL paths or queries, proxy addresses or credentials, cookies, headers, exception
messages or the database path. The access log goes to stderr without query strings.

## Endpoints

| Endpoint | Parameters | Answer |
|---|---|---|
| `GET /api/defense/status` | | totals and rates, number of domains (and blocked ones), providers, challenge types, store state |
| `GET /api/defense/domains` | `limit` (50, 1 to 500), `offset`, `blocked_only`, `provider`, `order` (`last_seen`, `blocked`, `domain`) | one entry per host: counts, rates, first and last seen, first and last detection, latest result |
| `GET /api/defense/events` | `domain`, `provider`, `challenge_type`, `outcome`, `since`, `until`, `limit` (100, 1 to 1000), `offset` | events, newest first |
| `GET /api/defense/diagnostics` | `domain` | ruleset version, library defaults, recovery catalog state and, for `domain`, recommended actions and catalog links |

- `outcome`: `success`, `blocked`, `rate_limited`, `server_error`, `auth_expired`, `auth_required`, `network_error`,
  `other_error`. Everything but `success` counts as a failure. `blocked_total` does not include `rate_limited`.
- A detection is an event that was blocked or rate limited, or that names a provider.
- `since` and `until` are inclusive ISO 8601 times with a timezone: write `2026-12-22T10:00:00Z` (a `+` in a query string
  must be sent as `%2B`).
- `domain` is a bare host name. A host that was never seen gives an empty result, not an error.
- An invalid value gives `422` with the parameter's name; what was sent is not repeated.
- Catalog links are served without their query string, and the catalog's `notes` are not served.
- `defaults` in diagnostics are the library's defaults (`monitoring_enabled` is read from the server's own environment),
  not the settings of the processes that write.

## Examples

```bash
export OMNISCRAPE_API_TOKEN=change-me
omniscrape serve --db defense.db &
H="Authorization: Bearer change-me"

curl -H "$H" "http://127.0.0.1:8765/api/defense/status"
curl -H "$H" "http://127.0.0.1:8765/api/defense/domains?blocked_only=true"
curl -H "$H" "http://127.0.0.1:8765/api/defense/events?domain=shop.example&outcome=blocked&limit=5"
curl -H "$H" "http://127.0.0.1:8765/api/defense/events?since=2026-12-01T00:00:00Z&limit=1"
curl -H "$H" "http://127.0.0.1:8765/api/defense/diagnostics?domain=shop.example"
```

`status`, for two successful fetches and one Cloudflare challenge:

```json
{"generated_at": "2026-12-22T17:02:26.989416Z", "schema_version": 1, "ruleset_version": "2026-12-21.1",
 "store": {"backend": "sqlite", "state": "ok", "retention_days": 7, "max_events": 50000, "dropped": 0, "errors": 0, "last_error": null},
 "totals": {"requests_total": 3, "success_total": 2, "failure_total": 1, "blocked_total": 1, "rate_limited_total": 0,
            "auth_expired_total": 0, "auth_required_total": 0, "server_error_total": 0, "network_error_total": 0,
            "other_error_total": 0, "success_rate": 0.6667, "failure_rate": 0.3333},
 "domains_total": 2, "domains_blocked": 1,
 "providers": {"cloudflare": {"count": 1, "last_seen": "2026-12-22T17:02:25.103507Z"}},
 "challenge_types": {"challenge": 1}}
```

One item of `events`:

```json
{"seq": 3, "timestamp": "2026-12-22T17:02:25.103507Z", "event_type": "fetch", "domain": "shop.example",
 "outcome": "blocked", "provider": "cloudflare", "challenge_type": "challenge", "kind": "challenge", "confidence": 0.97,
 "http_status": 403, "recommended_action": "use_recorded_session",
 "alternative_actions": ["use_official_api", "contact_site_owner", "use_licensed_provider"], "retry_allowed": false,
 "tier": 1, "latency_ms": 120.0, "rule_ids": ["cloudflare.cf_mitigated_challenge"], "auth_expired": false, "error_type": null}
```

## When there is nothing to show

`store.state` in `status` and `diagnostics` says why:

| State | Meaning |
|---|---|
| `ok` | the store can be read; zero counts mean nothing was recorded |
| `waiting` | the database file does not exist yet |
| `error` | the file cannot be read (`last_error` names the kind: locked, not a database, another application's database...). `domains` and `events` answer `503` |

With a crawl cache, a page answered from the cache file (`--cache-mode replay`) makes no request and records nothing, so
`requests_total` can be lower than the pages of the crawl; an unchanged page (HTTP 304) counts as a success.

`serve` refuses to start on a file that is not a monitoring database, and does not modify it. Events are answered one
query at a time, so many simultaneous requests wait their turn instead of each loading the database into memory.

## Settings

`OMNISCRAPE_DEFENSE_DB`, `_STORE`, `_RETENTION_DAYS` and `_MAX_EVENTS` apply to the server too. Its retention and event
limits only limit what it shows, so give it the writers' values if they differ from the defaults (7 days, 50000).
`OMNISCRAPE_RECOVERY_CATALOG` adds your own links to `diagnostics`.

To embed it in your own ASGI server:

```python
from omniscrape.api import ApiSettings, create_app, open_monitor

app = create_app(open_monitor(db="defense.db"), ApiSettings(token="change-me"))
```

`ApiSettings(host=...)` must name the address you listen on: without a token a non-loopback value is refused.
