# listmonk field test

**Unchanged `dbcheck init` and `dbcheck run` crashed on listmonk's indexed materialized views (`KeyError: 'mat_dashboard_charts'`).** Running the unchanged S2 detector directly against unmodified `listmonk.exe` v6.2.0 found one real `high_filter_rejection` plan issue on `GET /api/subscribers?list_id=5` and missed overlapping-list duplication on `GET /api/subscribers?list_id=3&list_id=4` because `pagination` mode sends 0-based offsets as `page` and ignores within-page duplicates.

## Setup

- Target: [listmonk v6.2.0](https://github.com/knadh/listmonk/tree/ef0a75872463f10a4848af6c547d1c057405453a) (`ef0a75872463f10a4848af6c547d1c057405453a`, tag object `cfc9df58b134cfd04c69a17770bfaf3c9ffd0be2`).
- Binary: official release asset `listmonk_6.2.0_windows_amd64.tar.gz`, SHA-256 `4c05f28d267d4e9cfb85e1ab9ba32cde50954ac5715472721a5325cd0a39880e` (`v6.2.0 (ef0a7587 2026-06-26T10:21:29Z, windows/amd64)`). No upstream files were modified.
- Database: dedicated `dbcheck-listmonk-pg16` container running PostgreSQL 16.16 on `127.0.0.1:55435`, created by `dbcheck`.
- Migrations and server: [target.py](target.py) runs `listmonk.exe --config config.toml.sample --install --yes --idempotent` for schema/migrations and `listmonk.exe --config config.toml.sample --passive` for HTTP serving, overriding connection settings via `LISTMONK_*` env vars.
- Disabled delivery: `settings` disables all `smtp` and `bounce.mailboxes` entries (pointed at `127.0.0.1:9`), `app.check_updates`, `app.send_optin_confirmation`, `bounce.enabled`, `bounce.webhooks_enabled`, `app.notify_emails`, and `messengers`. Startup logs confirmed `running in passive mode. won't process campaigns.`
- Auth: [prepare.py](prepare.py) writes a random synthetic API token into local `../dbcheck-listmonk/dbcheck.flows.json` (not committed). [target.py](target.py) stores only its SHA-256 hex digest for API user `dbcheck-api` under Super Admin role `id=1`.
- Fixture (`scaleRowsPerRootTable=2000`, `16,087` total public rows):
  - `10,002` subscribers (upstream `install` creates IDs 1–2; synthetic `sub-000001@example.invalid`..`sub-010000@example.invalid` are IDs 3–10002).
  - Newest 200 synthetic subscribers (IDs 9803–10002) share `created_at = 2026-06-01T00:00:00Z` to model a batch import.
  - List 3 (`Overlap Alpha`): 2,000 subscribers (IDs 8003–10002).
  - List 4 (`Overlap Beta`): 2,000 subscribers (even half of List 3, 1,000 overlapping + IDs 6003–7002 disjoint). Union `{3, 4}` has **3,000** distinct subscribers and **4,000** join rows.
  - List 5 (`Solo List`): 2,000 oldest synthetic subscribers (IDs 3–2002), disjoint from Lists 3 and 4, unique `created_at`.

## CLI blocker

Both unchanged CLI commands ran `listmonk.exe --install` successfully on PostgreSQL 16.16 and then crashed during `introspect_schema()`:

| Command | Exit | Error |
|---|---:|---|
| `python -m dbcheck.cli init --repo ../dbcheck-listmonk` | 1 | `KeyError: 'mat_dashboard_charts'` at `dbcheck/cli.py:169` -> `dbcheck/introspect/pg_catalog.py:310` |
| `python -m dbcheck.cli run --repo ../dbcheck-listmonk --json` | 1 | `KeyError: 'mat_dashboard_charts'` at `dbcheck/cli.py:94` -> `dbcheck/introspect/pg_catalog.py:310` |

`pg_catalog.py` filters ordinary tables (`c.relkind = 'r'` at lines 154 and 185), omitting materialized views (`relkind = 'm'`), while the index query (lines 288–310) omits `t.relkind = 'r'` and crashes on listmonk's three indexed materialized views (`mat_dashboard_charts`, `mat_dashboard_counts`, `mat_list_subscriber_stats`). The trigger query (lines 322–336) omits `c.relkind = 'r'` as well.

Because `dbcheck init` and `dbcheck run` exited before creating a run archive, [run_direct.py](run_direct.py) ran the unchanged `run_s2_scale_explain` function against unmodified `listmonk.exe` on `dbcheck_tpl_scale`, and [audit.py](audit.py) checked SQL ground truth, HTTP pagination, and PostgreSQL logs on a separate clone. Sanitized results are stored in [observations.json](observations.json).

## Independent comparison

| Route | `dbcheck` S2 direct | SQL ground truth | Independent HTTP (`page=1..20`, `per_page=10`) |
|---|---|---|---|
| `GET /api/subscribers` | 0 findings, 10q (`p95=408.72ms`) | 10,002 distinct, 4 data SQL | 200/200 distinct, exact order, `total=10002` |
| `GET /api/subscribers?list_id=5` | `high_filter_rejection_23b5f45b` (4,000 removed / 50 kept, ratio `0.988`, 2,046 shared hits) | 2,000 distinct, 4 data SQL, 4,000 rows removed on `subscriber_lists` | 200/200 distinct, exact order, `total=2000` |
| `GET /api/subscribers?list_id=3&list_id=4` | 0 `dual_limit` findings; 0 `pagination` findings (`page=0,10,20`) | 3,000 distinct, **4,000** join rows (+1,000) | **133/200** distinct, 20/20 pages with within-page dups, **7** cross-page dup IDs (`[1,2]..[19,20]`), `total=4000` |
| `GET /api/subscribers?list_id=3&list_id=4&order_by=created_at&order=desc` | 0 `dual_limit` findings; 0 `pagination` findings (`page=0,10,20`) | 3,000 distinct, **4,000** join rows (+1,000), no tie-breaker in `ORDER BY` | **133/200** distinct, 20/20 pages with within-page dups, **7** cross-page dup IDs, `total=4000` |
| `GET /api/subscribers?list_id=3&order_by=created_at&order=desc` | 0 `dual_limit` findings; 0 `pagination` findings (`page=0,10,20`) | 2,000 distinct, 200 tied `created_at`, no tie-breaker in `ORDER BY` | 200/200 distinct, same set, **120/200** positions out of `id DESC` order (`9803..9923` ascending after `9924`), `total=2000` |

Additional HTTP observations:
- `per_page=50` on `overlap` and `overlap_created` returned 133/200 distinct across pages 1–4, within-page duplicates on 4/4 pages (17 on pages 1 and 4, 16 on pages 2–3), and 1 cross-page duplicate (`9936`) between pages 2 and 3 (66 within-page + 1 cross-page = 67 duplicate positions). Both sweeps repeated identically.
- `per_page=10&page=9999` returned `{"results": null, "total": ...}` instead of `[]` on all five routes.
- Root cause of overlap duplication: `queries/subscribers.sql:291-319` (`query-subscribers` and `query-subscribers-count`) runs `LEFT JOIN subscriber_lists ... WHERE subscriber_lists.list_id = ANY($1::INT[])` without `DISTINCT` or `GROUP BY`.
- Root cause of unstable `created_at` ordering: `internal/core/subscribers.go:106-112` and `internal/core/core.go:75` omit a secondary `subscribers.id` tie-breaker when `order_by` is set.
- Root cause of `list_id=5` filter rejection: List 5 contains the oldest subscriber IDs (3–2002), so walking `subscriber_lists_pkey` backwards for `ORDER BY subscribers.id DESC LIMIT 50` scans and discards all 4,000 rows for Lists 3 and 4 first (`Index Scan` in S2, `Index Only Scan` in audit).
- `page`/`per_page` semantics: `cmd/main.go:290-297` configures `knadh/paginator` with 1-based `page` and `per_page` (`DefaultPerPage=20`, `MaxPerPage=50`). Requesting `page=0,10,20` clamps `page=0` to `1` and skips straight to pages `10` and `20`. Requesting `page=0,1,2` (`per_page=1`) returns page `1` twice (`crossPairs=[[0, 1]]`).

## Detector gaps

1. **Blocker: indexed materialized views crash `introspect_schema()`.** Filter `t.relkind = 'r'` on indexes (`dbcheck/introspect/pg_catalog.py:288-310`) and `c.relkind = 'r'` on triggers (`:322-336`), or skip names absent from `tables`.
2. **High: no 1-based `page` / `per_page` pagination mode.** `dbcheck/suites/pagination.py:124-127` always passes `offset = page_idx * cfg.page_size`. On listmonk, `offsetParam: "page"` silently probes pages `1`, `10`, and `20` and reports `findings: []` with `error: null` on all four list routes. At `pageSize=1`, clamping `page=0` to `1` returns identical pages 0 and 1. Add a `page` mode (e.g. `paginationStyle: "page"` starting at `page=1`, step `1`).
3. **High: within-page duplicates are ignored.** `dbcheck/suites/pagination.py:173-175` checks `prev_page_offset != offset`. On `overlap` with `page=0,10,20` (`per_page=10`), every page contained 3 duplicate IDs (21/30 distinct) and the detector emitted 0 findings. Even with 1-based `page=1,2` at `per_page=50`, overlap duplicates stay within each page until page 3. Record and report within-page duplicate IDs.
4. **Medium: `pg_stat_statements` counts transaction wrappers and `EXPLAIN`.** S2 reported `queries: 10` on every route because listmonk executes 3 read-only transactions (`BEGIN`/`EXPLAIN`/`ROLLBACK`, `BEGIN`/`SELECT COUNT`/`ROLLBACK`, `BEGIN`/`SELECT`+`WITH`/`ROLLBACK`), vs 4 data statements in PG logs.
5. **Medium: missing Go Echo route discovery and `topPlanNode` conflation.** `dbcheck/introspect/routes.py` does not scan Echo handlers (`cmd/handlers.go`). On `GET /api/subscribers?list_id=5`, `metrics.topPlanNode` reports `Seq Scan` (from the separate `COUNT(*)` query) even though the finding fired on `Index Scan` on `subscriber_lists`.
6. **Low: no total-vs-distinct check and `results: null` past-end handling.** `pagination.py` ignores `data.total` (4,000 vs 3,000 distinct) and expects a JSON list rather than `null` on empty past-end pages.

## Repeat on Windows

`../dbcheck-listmonk` already contains the verified `v6.2.0` binary, `dbcheck.config.json`, and `dbcheck.flows.json` (with a local synthetic API token). On a fresh checkout, run:

~~~powershell
git clone --depth 1 --branch v6.2.0 https://github.com/knadh/listmonk.git ../dbcheck-listmonk
New-Item -ItemType Directory -Force ../dbcheck-listmonk/.dbcheck
# Download listmonk_6.2.0_windows_amd64.tar.gz and listmonk_6.2.0_checksums.txt from v6.2.0 release,
# verify SHA-256 4c05f28d267d4e9cfb85e1ab9ba32cde50954ac5715472721a5325cd0a39880e, extract listmonk.exe into .dbcheck/
python experiments/listmonk/prepare.py --allow-blocked-init
~~~

To rerun the current blocker reproduction, direct S2 run, and independent audit from the `dbcheck` root:

~~~powershell
python -m dbcheck.cli init --repo ../dbcheck-listmonk
python -m dbcheck.cli run --repo ../dbcheck-listmonk --json
python experiments/listmonk/run_direct.py
python experiments/listmonk/audit.py
~~~

Once `pg_catalog.py` skips materialized-view indexes (and optionally `pagination.py` adds 1-based page mode), rerun `python -m dbcheck.cli init --repo ../dbcheck-listmonk` and `python -m dbcheck.cli run --repo ../dbcheck-listmonk --json`. Both `init` and `run` can reuse the existing `../dbcheck-listmonk/dbcheck.config.json` and `dbcheck.flows.json`.
