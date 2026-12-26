# dbcheck

Language-agnostic PostgreSQL 16 verification runner for HTTP APIs. Configure your flows and SQL invariants once in `dbcheck.flows.json`, then run deterministic concurrency bursts, `auto_explain` query-plan checks, N+1 growth probes, pagination sweeps, and regression diffs against disposable database clones.

Works against any backend that speaks HTTP and PostgreSQL 16 (tested across Python, Go, PHP, Node.js, TypeScript, and Haskell apps). Built to give CI pipelines and AI agents a compact JSON packet instead of verbose raw logs.

## Real Bugs Caught in Open-Source Apps

Every finding below was reproduced locally against pinned official releases on disposable PostgreSQL 16 databases and verified independently via direct HTTP and SQL checks.

| App | Finding | Evidence |
|---|---|---|
| **Firefly III 6.7.24** | Duplicate-hash TOCTOU race (`error_if_duplicate_hash=true`) | Confirmed `3/3`, shrunk to `minimal_concurrency=2`: 4 concurrent identical requests returned `[200, 200, 200, 200]` (`4` journals, `1` distinct `import_hash_v2`) vs sequential `[200, 422, 422, 422]` (`1` journal). |
| **Gitea 28.5.0** (blind holdout) | Per-issue N+1 on issue lists | `limit=5 -> 441` SQL to `limit=50 -> 2,636` SQL (`slope=48.78`, `p95=3113.49ms`); label-filtered `387 -> 2,613` (`slope=49.47`). |
| **Shlink 5.2.1** (blind) | Per-item N+1 on short URL lists | `15 -> 105` SQL across `itemsPerPage=5 -> 50` (`slope=2.0`, `104` plans captured). |
| **Mealie 3.33.0** | Populated recipe suggestions N+1 | `180 -> 619` CLI calls (`maxMissingFoods=12`); independent audit confirmed `176 -> 615` SELECTs (`+439`). |
| **listmonk 6.2.0** | Duplicate subscribers across overlapping lists | `10` repeated IDs across 2 sort orders (`2/2` confirmed); independent check saw `20` distinct in `30` positions. |
| **Paperless-ngx 3.6.3** | Missing `.distinct()` on `tags__name__icontains=grp-` | `45/100` distinct IDs across 4x25 pages (`44` duplicated IDs, `2/2` confirmed). Zero engine edits required. |
| **PostgREST 18.0** (blind, v2) | Correlated `Seq Scan on comments` on embedded list | `rows_removed=7,996,000` (`ratio=1.0`, `shared_blocks=68,000`, `p50=350.78ms`, `8.0x` slower than without comments embed), matching the automatic `UNINDEXED_FK` lint on `comments.article_id`. |
| **Miniflux 2.3.7** | `WindowAgg` temp disk spills | Attributed `1,951` temp blocks directly to the writing `WindowAgg` node on both feed endpoints. |
| **Gotify 3.2.0** | Backward index filter rejection + startup query storm | `40,017` rows discarded to return `51`; startup probe logged `2,001` `UPDATE` calls and `2,001` plugin reads per boot. |
| **Saleor 3.23.56** (blind holdout) | High filter rejection on GraphQL variants | `Index Scan on product_productvariant` discarded `1,900/2,000` rows (`95%`, `0.863ms`). |

Clean controls passed with zero false positives across **Healthchecks 5.1**, **Vikunja 2.9.1**, **Memos 26.11.3** (opaque string cursors), **Fider**, and **Directus 12.8.0** (v2, GraphQL `3/3` SQL, `100/100` pages, `164` OpenAPI routes discovered).

Full logs and scorecards: [experiments/RESULTS.md](experiments/RESULTS.md), [experiments/VALIDATION.md](experiments/VALIDATION.md), and [experiments/V2_VALIDATION.md](experiments/V2_VALIDATION.md).

## Repeat-Run Token & Time Savings (Shlink 5.2.1)

Measured with isolated `gemini-helium-xhigh` runs executing the same audit task on identical `2,000`-row Shlink 5.2.1 databases ([PROTOCOL.md](experiments/eval/PROTOCOL.md), [VALIDATION.md](experiments/VALIDATION.md)):

| Arm | Mode | Hits | FP | Tool calls | Wall time | Uncached tokens (in+out) | Total incl. cache |
|---|---|---:|---:|---:|---:|---:|---:|
| `ai_only` | `single` | `1/1` | 0 | 22 | `587.0s` | `149,102` | `1,439,051` |
| `ai_plus_dbcheck` | `cold` (setup once) | `1/1` | 0 | 23 | `543.0s` | `173,933` | `1,439,097` |
| `ai_plus_dbcheck` | `warm` (repeat CI) | **`1/1`** | **0** | **`3`** | **`88.0s`** | **`50,454`** | **`98,802`** |

Once `dbcheck.flows.json` exists for a covered bug class, repeat runs cut uncached tokens **3.0x**, total tokens including cache **14.6x**, tool calls **7.3x**, and wall time **6.7x**, breaking even at **`N* = 2` runs**.

## Planted-Bug Mutation Suite

Standalone FastAPI + `psycopg` target with 8 planted database bugs and 4 clean controls ([results.json](experiments/mutation_suite/results.json)):

| Revision | True positives | False positives | Clean controls |
|---|---:|---:|---:|
| Frozen v1 (`d5fdc20`) | `3/8` | `0/4` | `4/4` |
| Post-fix (`4b7c03d`) | `6/8` | `0/4` | `4/4` |
| v2 (`4cbff47`, frozen tree `ff22dfc`) | **`8/8`** | **`0/4`** | **`4/4`** |

Checks on v2 caught `deadlock_40p01`, `lost_update`, `invariant_violation`, `n_plus_one` (POST JSON body), `pagination_overlap`, `total_mismatch`, `cursor_skip_bug`, and `soft_delete_bug` (`pagination_mismatch` via `expectedIdsSql`).

## What dbcheck Tests

- **S1 Concurrency (`s1`):** barrier-synchronized `same_key_burst` (with automatic concurrency shrinking and `${accepted}` / `${concurrency}` / `workerVars` support) and `deadlock_pair` (`40P01` detection via `pg_stat_database.deadlocks` and logs).
- **S2 Scale, Plans & Pagination (`s2`):** `dual_limit` N+1 slope detection (query string and JSON body via `limitBodyPath`), `auto_explain` plan capture (temp spills, `Seq Scan`, high filter rejection), `explain_probe`, and `pagination` sweeps across offset, numbered pages, and scalar cursors (`uniqueIds`, `totalPath` + `totalSql`).
- **S3 Pool & Locks (`s3`):** idle-in-transaction timeouts and lock-wait probes.
- **S4 Boundary & Cascade (`s4`):** boundary inputs and cascade-delete checks.
- **Safe Disposable Postgres:** runs against labeled loopback `postgres:16-alpine` containers with ownership markers before dropping or cloning template DBs.

### V2 Detector Additions (merged from `feat/v2-detectors`)
- Automatic `UNIQUE_NULLS_DISTINCT` and `UNINDEXED_FK` schema lints in `dbcheck.init.md`.
- OpenAPI route discovery (`openapiFile` and `openapiUrl`).
- POST/GraphQL JSON-body pagination (`cursorBodyPath`, `pageBodyPath`) and `expectedIdsSql` ordered completeness checks.
- `logFile` tailing and PostgreSQL 16 `GENERIC_PLAN` fallback when `auto_explain` logs overflow.
- Advisory `singleActiveSession` burst probe metadata.

## Quickstart

Requires Python `>=3.11` and Docker Desktop (for managed PostgreSQL 16).

```bash
pip install -e ".[dev]"
```

Run against a target repository:

```bash
# 1. Start disposable PG16, apply migrations, inspect pg_catalog, emit dbcheck.config.json & dbcheck.init.md
dbcheck init --repo /path/to/app

# 2. Author dbcheck.flows.json using dbcheck.init.md, then run all suites
dbcheck run --repo /path/to/app --json --save-baseline

# 3. Re-verify one finding ID after a fix
dbcheck verify --id <finding_id> --repo /path/to/app

# 4. Compare two run reports
dbcheck diff --base dbcheck-baseline.json --head /path/to/run.json

# 5. Clean managed databases (add --remove-container to delete the PG16 container)
dbcheck clean --repo /path/to/app --remove-container
```

Exit codes: `0` = `PASS`, `1` = `FAIL` (findings confirmed), `2` = `INCONCLUSIVE` (for example, empty sample preventing N+1 slope measurement).

## Repository Layout

- `dbcheck/cli.py`: `init`, `run`, `verify`, `diff`, `clean` commands.
- `dbcheck/config/`: Pydantic v2 schemas (`DbcheckConfig`, `FlowsFile`, `AttackSpec`) and repo autodetection.
- `dbcheck/introspect/`: `pg_catalog` introspection, route discovery, coverage tracking, and `dbcheck.init.md` generator.
- `dbcheck/runtime/`: managed PostgreSQL 16 lifecycle, template cloning, and app process runner.
- `dbcheck/suites/`: Suites S1 to S4, pagination, cursor checks, and flow executor.
- `dbcheck/analyze/` & `dbcheck/report/`: fingerprinting, diffing, compact JSON packet emitter, and run archive store.
- `experiments/`: benchmark harness (`score.py`), real-app audits (`RESULTS.md`, `VALIDATION.md`, `V2_VALIDATION.md`), mutation suite, and paired AI eval (`eval/PROTOCOL.md`, `eval/compare.py`).
- `tests/`: unit and integration tests (`172 passed, 1 skipped`).

## Running Tests

```bash
pytest -q
```

## Scope

`dbcheck` executes the flows, parameters, and SQL invariants defined in `dbcheck.flows.json` (plus `init` schema introspection). Its detection coverage applies to those configured endpoints and supported probe modes (concurrency bursts, deadlocks, `dual_limit` N+1, pagination/totals, query plans, startup queries, boundaries, and cascades). See [experiments/RESULTS.md](experiments/RESULTS.md), [experiments/VALIDATION.md](experiments/VALIDATION.md), and [experiments/V2_VALIDATION.md](experiments/V2_VALIDATION.md) for exact per-app coverage and audit notes.
