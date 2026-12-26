# Umami fixture prep and independent audit

Umami v3.5.1 (`4ec811d74d063710dc8f1785b629e8f02fe2c92b`) applied all 27 SQL migrations (29 tables) on PostgreSQL 16.16 (`dbcheck-umami-pg16`, `127.0.0.1:55442`) and ran live via `next dev` without a production build. All eight seeded timezone windows and live `POST /api/send` ingestion matched independent PostgreSQL queries exactly.

## Setup

- Upstream clone: `../dbcheck-umami`, pinned at tag `v3.5.1` (commit `4ec811d74d063710dc8f1785b629e8f02fe2c92b`). No tracked upstream files were modified.
- JS dependencies: installed with `npx -y pnpm@12.3.4 install --frozen-lockfile --config.manage-package-manager-versions=false` (`PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`), then generated Prisma client 7.10.1 (`prisma generate && node scripts/build-prisma-client.js`). Skipped `next build`, tracker/recorder/geo/OpenAPI builds, ClickHouse, Redis, and Kafka.
- Runtime (`next dev -H 127.0.0.1 -p <PORT>` in [target.py](target.py)): sets `DISABLE_BOT_CHECK=1`, `DISABLE_TELEMETRY=1`, `DISABLE_UPDATES=1`, `NEXT_TELEMETRY_DISABLED=1`, strips optional backend URLs (`CLICKHOUSE_URL`, `REDIS_URL`, `KAFKA_BROKER`, `CLOUD_MODE`, `DATABASE_REPLICA_URL`), and keeps `app_secret` local in `../dbcheck-umami/.dbcheck/app_secret`. Synthetic API key (`umami_` prefix, SHA-512 hashed in `api_key`) lives only in `../dbcheck-umami/dbcheck.flows.json`.
- Schema init: `schemaHash=sha256:e2812b833f96f575b786fa6bd3c3871d3cc130b487cb72f84dfd1f379a99f0e4`, `tables=29`, `routes=0`.
- Fixture (`scaleRowsPerRootTable=2000`): 1 admin user, 1 API key, 1 website (`11111111-1111-4111-8111-111111111111`), 2,145 sessions, and 4,145 events (4,000 bulk scale events strictly before `2026-06-14`, 120 tied-timestamp pageviews at `2026-06-15T12:00:00Z`, 23 boundary pageviews across `Asia/Kolkata` and `America/New_York` DST transitions, plus 1 custom event `event_type=2` and 1 performance event `event_type=5`).

## Independent HTTP vs SQL results

[audit.py](audit.py) created `dbcheck_tmp_umami_audit`, applied upstream SQL migrations, seeded synthetic rows, launched `next dev`, reconciled HTTP responses against PostgreSQL `date_trunc(..., created_at AT TIME ZONE tz)`, tested live `POST /api/send` ingestion, and dropped the clone. Evidence is saved in [observations.json](observations.json).

- `GET /api/heartbeat`: `200`. Unauthenticated `GET /api/websites/{id}/pageviews`: `401`.
- Custom (`event_type=2`) and performance (`event_type=5`) events were excluded from pageviews.

| Window | Timezone / unit | SQL pageviews | API pageviews | Match |
|---|---|---|---|---|
| `ist_jun_utc` (`2026-06-14..16`) | `UTC` / `day` | `06-14: 4`, `06-15: 126` | same | true |
| `ist_jun_kolkata` (`2026-06-14..16`) | `Asia/Kolkata` / `day` | `06-14: 1`, `06-15: 127`, `06-16: 2` | same | true |
| `dst_spring_utc` (`2026-03-07..09`) | `UTC` / `day` | `03-08: 7` | same | true |
| `dst_spring_ny` (`2026-03-07..09`) | `America/New_York` / `day` | `03-07: 1`, `03-08: 6` | same | true |
| `dst_spring_ny_hour` (`2026-03-08T04..09Z`) | `America/New_York` / `hour` | `23h: 1`, `00h: 2`, `01h: 1`, `03h: 3` | same | true |
| `dst_fall_utc` (`2026-10-31..11-02`) | `UTC` / `day` | `11-01: 6` | same | true |
| `dst_fall_ny` (`2026-10-31..11-02`) | `America/New_York` / `day` | `10-31: 1`, `11-01: 5` | same | true |
| `dst_fall_ny_hour` (`2026-11-01T03..08Z`) | `America/New_York` / `hour` | `23h: 1`, `00h: 2`, `01h: 3` | same | true |

- Live ingestion (`POST /api/send`): three requests (`2026-06-20T18:29:59Z` pageview, `2026-06-20T18:30:00Z` pageview, `2026-06-20T18:30:00Z` custom event `signup`) returned `[200, 200, 200]` and inserted 3 rows within the 10s settle window. Pageviews reconciled as `UTC: {06-20: 2}` and `Asia/Kolkata: {06-20: 1, 06-21: 1}`.
- Tied-timestamp events (`GET /api/websites/{id}/events`, `page=1..4`, `pageSize=30`): returned 120/120 distinct rows (0 duplicates in this snapshot).
- Metrics (`GET /api/websites/{id}/metrics?type=path&limit=5&offset=0`): returned a 5-element JSON array.

## Gaps and observations

1. **`dbcheck init` hangs walking `node_modules`.** `dbcheck/introspect/routes.py` (`_scan_fastapi_ast`, `_scan_js_routes`) and `dbcheck/introspect/django_routes.py` (`_find_root_urlconfs`) call `repo_root.rglob(...)` five times and filter `node_modules` only after traversal. On Umami's 1,011 pnpm packages, `dbcheck init` exceeded 8 minutes without finishing. [prepare.py](prepare.py) bypasses route scanning when `node_modules` exists and calls `introspect_schema` and `render_init_brief` directly.
2. **DST fall-back bucket folding.** On `dst_fall_ny_hour`, `01:30 EDT` (1 view) and `01:30 EST` (2 views) merge into one `2026-11-01T01:00:00Z` bucket because `getDateSQL` (`../dbcheck-umami/src/lib/prisma.ts:101-106`) drops timezone offsets via `to_char(date_trunc('hour', created_at at time zone tz), ...)`. API output matches PostgreSQL directly.
3. **Pagination semantics and missing tie-breaker.** `/api/websites/{id}/events` uses 1-indexed `page` and `pageSize` (mismatching `dbcheck/suites/pagination.py`'s offset model) and orders only by `created_at desc` without `event_id` (`../dbcheck-umami/src/queries/sql/events/getWebsiteEvents.ts:72`). `dbcheck.flows.json` uses `explain_probe` for pageviews/stats and `dual_limit` for events and metrics.

## Commands

Prepared local files in `../dbcheck-umami`: `dbcheck.config.json`, `dbcheck.init.md`, `dbcheck.flows.json`.

~~~powershell
python experiments/umami/prepare.py
python experiments/umami/audit.py
python -m dbcheck.cli run --repo ../dbcheck-umami --json
~~~

`dbcheck run` has not been executed yet; parent can run it against the prepared config and flows.
