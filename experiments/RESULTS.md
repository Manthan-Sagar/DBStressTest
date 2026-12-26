# dbcheck field trials

## How to read the results

Each experiment uses a pinned application, synthetic records, local HTTP and a disposable PostgreSQL database. A pass covers only the requests and assertions listed for that fixture. A failed launch, rejected request or unsupported check gets no score. A query plan can establish temporary I/O or filtering but cannot establish the best production index.

The independent checks use application responses and database observations outside the detector. They can share fixture setup. This is an engineering feedback loop. Changes go into code, tests and reusable flows. No model weights change.

Run `python experiments/score.py NAME after` from the project root with a prepared sibling checkout named `dbcheck-NAME`. The [recorder](score.py) checks for a clean engine, checks the target revision and requires a fresh CLI packet pointing to a run archive. Each score records the Git tree for the engine directory so unrelated fixture commits do not change its identity. Packet bytes measure stdout size. They exclude setup, manual investigation and retries, and cannot establish token savings.

## Regression controls outside the twelve

### Miniflux 2.3.7

[Independent measurements](miniflux/REPORT.md) showed identical temporary files on two list endpoints and none on the unread filter. The old detector named a parent node because PostgreSQL includes child I/O in parent counters. Commit `a4f4fab` subtracts immediate child counters to attribute writes and preserves total I/O. The same change records unmeasured SQL counters as null for concurrent star toggles.

Run `61f750b-20261226T050559Z` found both writers but also suggested a missing index on a scan returning 20,001 of 60,000 entries. The scan alone does not support that conclusion. Commit `4311795` requires a large scan and a high rejection ratio for that suggestion. Run `61f750b-20261226T050858Z` reported exactly the two spills. Both identified WindowAgg writing 1,951 blocks. These two alerts represent one shared query pattern.

## 1. listmonk 6.2.0

**One missed correctness issue recovered.** Two overlapping lists had 4,000 memberships across 3,000 subscribers. The API returned 4,000 as the total. When the desired entity is a subscriber, the same person appears more than once. The [subscriber query](https://github.com/knadh/listmonk/blob/ef0a75872463f10a4848af6c547d1c057405453a/queries/subscribers.sql#L280-L318) joins memberships and counts rows. The test assumes the caller expects unique subscribers. We did not test delivery or establish that anyone receives duplicate mail.

1. The [initial test](listmonk/REPORT.md) failed before running a probe. The catalog reader tried to attach an index on the materialized view `mat_dashboard_charts` to a table that did not exist in its map. I reproduced the exception, restricted dependent metadata to the table types we actually collect in `44dddc5`, and confirmed init now sees 16 tables. Route discovery found zero Go routes. The flows supply the HTTP paths.
2. The [first CLI score](scores/listmonk-before.json) after the catalog fix has one filtering warning. The pagination probe asked for pages 0, 10 and 20. It saw 21 distinct IDs in 30 rows but ignored repeats inside each page. My [direct HTTP and SQL check](scores/listmonk-sql.json) on a separate clone found 20 distinct subscribers in the first 30 positions of pages 1, 2 and 3. Nine repeats were inside pages. The [longer audit](listmonk/observations.json) found 133 distinct subscribers in 200 positions.
3. Commit `6511825` adds numbered pages and an explicit uniqueness rule. The [rerun](scores/listmonk-after.json) found all 10 repeated IDs in both sort orders, twice each. Both single-list controls returned 30 distinct IDs and no overlap alerts. Count the two sort variants as one cause. dbcheck still needs a separate check to prove that the reported total is wrong.

The independent database log also explains the original filtering warning. One reverse index scan rejected 4,000 rows to return 50. This is a plan observation. No production performance impact was measured. All five query probes recorded 10 PostgreSQL calls per request at both limits, including transaction and planning statements.

The review used the same release binary, sample configuration and permissions file under a private fixture directory on port 55460. [prepare.py](listmonk/prepare.py) now produces the corrected flows by default. Pass `--baseline` for the old page sequence.

## 2. Mealie 3.33.0

**The detector gave an empty test a clean slope.** I ran an isolated copy of the application package on port 55461. The first fixture used the wrong UUID version. A subsequent token identified a different synthetic user than the database row. Both failures were excluded. After aligning UUIDs and the test credential, I ran eight list probes on the application and counted SELECT and WITH calls in a separate PostgreSQL clone.

| Request | Rows at limits 5 and 50 | SELECT or WITH calls | All calls reported by dbcheck |
|---|---|---|---|
| Recipes, name sort, food filter (each) | 5 and 50 | 13 and 13 | 17 and 17 |
| Garlic search | 5 and 50 | 14 and 14 | 20 and 20 |
| Tag filter | 5 and 50 | 14 and 14 | 18 and 18 |
| Tags | 5 and 50 | 9 and 9 | 13 and 13 |
| Foods | 5 and 50 | 12 and 12 | 16 and 16 |
| Suggestions with only garlic | 0 and 0 | 10 and 10 | 14 and 14 |

[Independent counts](scores/mealie-sql.json) agree with the [original score](scores/mealie-before.json) on flat query growth for the seven populated checks. The counters differ because dbcheck counts additional PostgreSQL statements. For suggestions, no growth estimate was possible. Commit `e11e724` uses returned row counts for the denominator, archives both sample sizes, and reports an inconclusive check when the comparison is invalid. A run with only inconclusive checks exits 2. A run with findings exits 1 and lists any incomplete checks.

The original 17 plan findings included three warnings for a 120-row tags table, even though the scan floor was 5,000 rows. Commit `e01e817` applies that floor to sequential scans even when they discard most rows. The most expensive observed filter was the garlic search, which discarded 23,800 of 24,000 ingredient rows in a sequential scan. Repeat appearances of the same query in other flows are not separate application bugs.

**Confirmed N+1 on populated suggestions.** Setting `maxMissingFoods=12` allowed the 12-ingredient recipes into the result set. The [second CLI run](scores/mealie-after.json) found 180 versus 619 calls. The separate [application audit](mealie/REPORT.md) counted 176 versus 615 SELECTs, the same increase of 439. I rechecked four sizes on an independent clone.

| Returned suggestions | SELECTs | Largest repetition count for one SQL fingerprint |
|---:|---:|---:|
| 5 | 176 | 53 |
| 10 | 311 | 98 |
| 20 | 545 | 176 |
| 50 | 615 | 199 |

The [four-size measurements](scores/mealie-suggestions-sql.json) and [database log](scores/mealie-plan-counts.json) point to ingredient extras, aliases and household relationships. The [loader](https://github.com/mealie-recipes/mealie/blob/43922816a2b8a06c232a7c290e3f9bf58caa831b/mealie/repos/_recipe_suggestions.py) prefetches substitutions but omits these associations. A batch load of the missing relationships is worth testing upstream. Repeated work depends on distinct ingredients, so 9.76 additional statements per item describes the measured endpoints only.

Two corrections after that run matter when reading the archived score. First, the incomplete probe correctly reports 0/0 in its reason but includes a stale `returned` array from the previous probe. Second, the 36,339-line plan trace exceeded the old 5,000-line tail. Commit `a4404e8` removes the stale array and retries truncated log capture once with a larger bound. Replaying the real markers recovered 615 plans. A regression test also covers an empty first probe, where the stale variable would have been undefined.

## 3. Gotify 3.2.0

The [baseline](scores/gotify-before.json) and [rerun](scores/gotify-after.json) agree with the [independent audit](gotify/REPORT.md). General history used two statements, application history three, at both page sizes. The application-specific query rejected 40,017 rows to obtain 51 through a backward index scan at limit 50. This is a useful query to profile. The benchmark did not establish the effect of changing the index.

The previous detector could send numeric offsets, which have a different meaning from Gotify's exclusive message ID cursor. Commit `efff16c` extracts a scalar cursor from the response and sends it back to the original endpoint. It never follows response URLs. With `since=20001`, 100 pages of 200 messages produced 20,000 distinct IDs and zero duplicate IDs. The independent audit additionally verified exact SQL order while 25 messages were being inserted. The built-in sweep ran on a stable clone and did not prove those stronger properties.

Startup exceeded the original 60-second deadline. I raised the fixture allowance to 300 seconds. PostgreSQL showed hundreds of repeated updates before readiness. The new startup measurements in `784b417` recorded 2,000 application list reads, 2,001 plugin configuration reads and 2,001 application updates on each suite launch. The [plugin manager](https://github.com/gotify/server/blob/f9b1bc6572545ab1aaec99c5d928d7708711233b/plugin/manager.go#L286-L302) updates each application after looking up its configuration. Startup repetitions are recorded separately from request timings and are not automatically counted as bugs.

## 4. Healthchecks 5.1

One attempt stopped when dbcheck could not verify the ownership marker. Inspection found the marker present. The old code also returned false on any PostgreSQL error, so the exact reason is unknown. Commit `411d152` distinguishes absent markers from lookup errors, gives connections ten seconds and restores the frozen template on failure. A simulated connection failure verified that the guard still refused deletion.

The [baseline](scores/healthchecks-before.json) passed, matching the [independent audit](healthchecks/REPORT.md) of 20 pings. However, expecting exactly 20 rows would give a false violation if the shrinker retried with two workers. Commit `67ff1da` lets the flow use the number of HTTP successes or workers in that trial. The [rerun](scores/healthchecks-after.json) matched both the check counter and event row count to successful requests in separate 20-worker and two-worker bursts. The audit also verified event sequence, one state transition and zero notifications. Those additional properties are outside these two built-in assertions.

## 5. Vikunja 2.9.1

[Independent checks](vikunja/REPORT.md) ([observations](vikunja/observations.json)) ran against the official Windows binary (`69a5f97`) with 2,000 synthetic tasks across two manual Kanban views and five buckets.

- The [baseline](scores/vikunja-before.json) (engine tree `9f1e4fa`) returned `INCONCLUSIVE` (exit 2). The Kanban board view returns 3 buckets at both `per_page=5` and `per_page=50`, so `dual_limit` could not measure growth. Flat project tasks measured `13/13` SQL statements on `5/50` rows (`slope=0.0`, 13 plans), and the 8-worker same-bucket move passed 2 invariants.
- Commit `5276532` added directory pruning (`source_files` in `routes.py` and `django_routes.py`), `workerVars` (stable prefix during shrinking with typed JSON substitution), `invariantClass` (`lost_update` vs `invariant_violation`), and per-burst `timeoutMs`. [extend.py](vikunja/extend.py) switched the board to `explain_probe` and added numbered flat-task pagination (`page`/`per_page`), a 3-worker conflicting move across buckets 1, 2, and 3 (`done` iff bucket 3), and an 8-worker WIP-limit race (`view 2`, `bucket 5`, `limit=2`).
- The [rerun](scores/vikunja-after.json) (`69a5f97-20261226T102628Z`, engine tree `7d7ebcc`) passed in `36.0s` (`179` packet bytes): board `explain_probe` recorded 20 SQL queries, flat tasks `13/13`, pagination returned `200/200` distinct IDs (`[50, 50, 50, 50]`), `move_task_same_bucket_burst` `8/8` accepted (`0` violations), `race_same_task` `3/3` accepted (`0` violations), and `bucket_capacity` `2/8` accepted (remaining 6 returned expected HTTP 412, `0` violations).
- All measurements match [observations.json](vikunja/observations.json). The audit additionally checked exact ASC task ordering and 10 repeated rounds of conflicting same-task moves (`0` duplicate rows, `0` `done` mismatches).

## 6. Firefly III 6.7.24

Firefly III (`6534e32`) ran via the official image `fireflyiii/core:version-6.7.24` against PostgreSQL 16.16 (`8,225` scale rows).

- The [baseline](scores/firefly-before.json) (`6534e32-20261226T102901Z`, engine tree `7d7ebcc`) returned `INCONCLUSIVE` (exit 2) after setting `timeoutMs=120000` on `transfer_same_key_burst`: `transactions_dual_limit` measured `17/17` SQL on `5/50` rows (`slope=0.0`, 16 plans), `accounts_dual_limit` received `2/2` asset accounts (flagged inconclusive), and 6 concurrent transfers kept global double-entry sum at `0`.
- [prepare.py](firefly/prepare.py) (`--after`) switched accounts to `explain_probe`, added per-success journal and debit/credit leg invariants using `${accepted}`, and added `firefly_duplicate_hash` (`concurrency=4`, `error_if_duplicate_hash=true`, expecting `[200, 422]`).
- **Confirmed upstream TOCTOU race.** The [rerun](scores/firefly-after.json) (`6534e32-20261226T103105Z`, engine tree `7d7ebcc`) returned `FAIL` (exit 1, `898` packet bytes) with `invariant_violation_a9dcdaf0` (`CONFIRMED`, `repro_confirm=3/3`, shrunk to `minimal_concurrency=2`: `2/2 returned 2xx; one_journal_only (actual=2, expect=1)`). `transfer_same_key_burst` passed 4/4 invariants (`6/6` accepted).
- The [independent audit](firefly/observations.json) confirmed the defect outside the detector:

| Trial (`error_if_duplicate_hash=true`) | HTTP statuses | Journal delta | `import_hash_v2` rows / distinct | Checking / Savings delta |
|---|---|---:|---|---:|
| Sequential (4 identical requests) | `[200, 422, 422, 422]` | 1 | `1 / 1` | `-5.00 / +5.00` |
| Concurrent trial 1 (4 simultaneous) | `[200, 200, 200, 200]` | 4 | `4 / 1` | `-20.00 / +20.00` |
| Concurrent trial 2 (4 simultaneous) | `[200, 200, 200, 200]` | 4 | `4 / 1` | `-20.00 / +20.00` |
| Concurrent trial 3 (4 simultaneous) | `[200, 200, 200, 200]` | 4 | `4 / 1` | `-20.00 / +20.00` |

The audit also reconciled single transfer (`25.00`), 12 same-direction concurrent transfers (`12/12`, `0` dirty legs, `0` null running balances), 12 opposite-direction concurrent transfers (`6+6`, `-25.50/+25.50`), and pages 1 to 4 (`200/200` distinct). Statement counts matched within 1 transaction-control query (`16/16` audit vs `17/17` dbcheck on transfers; `23/23` vs `24/24` on accounts).

## 7. Paperless-ngx 3.6.3

Paperless-ngx (`53e5bf0`) ran on Windows Python (`15,865` scale rows). The [independent audit](paperless/REPORT.md) ([observations](paperless/observations.json)) found that `GET /api/documents/?tags__name__icontains=grp-` omitted `.distinct()`, returning `45/100` distinct IDs across 4 pages of 25 and inflating API `count` to `3,600` vs `1,600` in SQL.

- The [baseline](scores/paperless-before.json) (`53e5bf0-20261226T103603Z`, engine tree `7d7ebcc`) ran `dual_limit` only and passed (`bugs=0`). All 7 document endpoints emitted `16/16` SQL statements (`tags_list` `9/9` on `5/12` rows), matching the audit exactly. Without a pagination probe, `docs_tag_name` passed silently.
- [extend.py](paperless/extend.py) added numbered pagination (`pageParam=page`, `limitParam=page_size`, `resultsPath=results`, `uniqueIds=true`, `pageSize=25`, `maxPages=4`) on `tags__name__icontains=grp-` plus four clean controls.
- **Zero engine changes required.** The [rerun](scores/paperless-after.json) (`53e5bf0-20261226T103739Z`, same engine tree `7d7ebcc`) returned `FAIL` (exit 1, `700` packet bytes) with `pagination_overlap_d3edfd40` (`CONFIRMED`, `repro_confirm=2/2`, `45/100` distinct IDs, `44` unique duplicated IDs). All four controls (`docs_all_pages`, `docs_tags_all_pages`, `docs_tags_in_pages`, `docs_inbox_pages`) returned `100/100` distinct IDs (`0` duplicates). As with listmonk, dbcheck does not yet assert API `count` (`3,600`) against SQL (`1,600`).

## 8. Umami 3.5.1 and Engine Freeze

Umami (`4ec811d`) ran via `next dev` (`6,294` scale rows). The [independent audit](umami/REPORT.md) ([observations](umami/observations.json)) matched PostgreSQL across all 8 timezone/DST windows (`UTC`, `Asia/Kolkata`, `America/New_York` spring and fall transitions) and 3 live `POST /api/send` events (`UTC: {06-20: 2}`, `Asia/Kolkata: {06-20: 1, 06-21: 1}`). On `dst_fall_ny_hour`, the repeated `01:30` EDT/EST hour folds into one `2026-11-01T01:00:00Z` bucket, matching Umami's `to_char(date_trunc('hour', created_at at time zone tz), ...)` SQL. `getWebsiteEvents.ts` orders by `created_at desc` without `event_id`, though the snapshot returned `120/120` unique rows (not classified as a confirmed defect).

- Route pruning check: `discover_routes("../dbcheck-umami")` returned `0` routes in `26.10s` (previously hung past 8 minutes walking 1,011 `node_modules` packages).
- The [baseline](scores/umami-before.json) (`4ec811d-20261226T103919Z`, engine tree `7d7ebcc`) passed in `49.6s`: `events_dual_limit` measured `6/6` SQL (`5/50` rows), `metrics_path_dual_limit` `5/5` (`5/20` rows), and all 3 `explain_probe` flows captured plans (`6/6/6` SQL).
- Pre-freeze patch `92e3e9b` (with regression tests in `tests/test_dual_limit.py` and `tests/test_evidence.py`):
  1. Send JSON `body` on `POST`/`PUT`/`PATCH` across warmup, `dual_limit` samples, latency samples, and `explain_probe` in `dbcheck/suites/s2_scale_explain.py` (previously only `_capture_auto_explain` sent `body`).
  2. Reject HTTP 200 JSON responses containing truthy `"errors"` in `_response_size` unless `resultsPath` explicitly selects `"errors"`.
  3. Match `step.attack.invariant_class` in `dbcheck verify` and refuse `PASS` if the `same_key_burst` probe never executed (closing a false-pass path when `invariantClass` changed in `dbcheck.flows.json`).
- **Frozen engine checkpoint.** Commit `92e3e9b`, `HEAD:dbcheck` tree `d5fdc20c83f72a83bcff5df135ba5d0388c7168d` (`160 passed, 1 skipped` in `49.99s` before holdouts).
- Post-patch validation [umami-after.json](scores/umami-after.json) (`4ec811d-20261226T104221Z`, frozen tree `d5fdc20`) passed with [extend.py](umami/extend.py) adding `events_tied_pages` (`120/120` distinct IDs across `[30, 30, 30, 30]`). dbcheck still has no built-in timezone-bucket vs SQL oracle, and `POST /api/send` was kept out of S2 read probes.

## Holdouts (Frozen Engine Tree `d5fdc20c83f72a83bcff5df135ba5d0388c7168d`)

No files under `dbcheck/` changed during holdouts 9 through 12.

### 9. Gitea 28.5.0

- The [frozen holdout run](scores/gitea-holdout.json) (`e8593fc-20261226T105330Z`, `37,192` scale rows, `75.1s`, `1,540` packet bytes) returned `FAIL` (exit 1) with **two alerts representing one shared per-issue N+1 root cause**:
  - `n_plus_one_d12e2526` (`issues_all_dual_limit`): `limit=5 -> 441q`, `limit=50 -> 2,636q` (`slope=48.78`, `p95=3113.49ms`).
  - `n_plus_one_b2cd00ab` (`issues_labels_dual_limit`): `limit=5 -> 387q`, `limit=50 -> 2,613q` (`slope=49.47`, `p95=2411.31ms`).
  - Both captured `plans: 0` because 2,600+ SQL statements overflowed the bounded log tail. Startup recorded `1,626` queries (`SELECT user`: `159`). `issues_search_bug_50` (`explain_probe`) recorded `2,965` queries.
  - Tied-timestamp pagination flows (`issues_tied_pagination`, `issues_labels_pagination`) returned `30/30` distinct IDs (`0` duplicates).
- The original `experiments/gitea/audit.py` hit the same log truncation at `--tail 4000`; switching it to `docker logs --since` (with `500000` fallback) and disabling `auto_explain` during counting produced [observations.json](gitea/observations.json): `issues_all` `311 -> 2,642` SQL, `issues_bug_backend` `447 -> 2,704` SQL, `issues_search_bug_50` `2,844` SQL. Top repeated queries at `limit=50` hit `user` (`425` to `456`), `attachment`, `label`, `project`, `issue_assignees`, and `repository` (`213` to `227` each), plus `issue_pin`, `reaction`, `issue_user`, and `review` (`163` to `179` each). Full walks matched SQL set and order identically: `2,000/2,000` (`issues_all`), `800/800` (`labels=bug,backend`), and `60/60` on tied-timestamp pages.

### 10. PLANKA 2.3.1

- Route pruning check: `discover_routes("../dbcheck-planka")` finished in `1.75s` (`0` routes). Windows Node failed to load the Linux `lodepng.node` addon inside `planka-prebuild`; commit `ef6f3a1` switched `_serve` to the official image `ghcr.io/plankanban/planka:2.3.1` with labeled cleanup while reusing the seeded PostgreSQL template.
- **Miss due to holdout flow design.** The [frozen holdout run](scores/planka-holdout.json) (`27219fd-20261226T105916Z`, `5,398` scale rows, `50.0s`, `178` packet bytes) returned `PASS` (exit 0). Both `explain_probe` query counts matched the audit (`board_show`: `17`, `list_todo`: `13`), and both single-target move bursts passed (`12/12` accepted, `0` violations).
- The [independent audit](planka/observations.json) exposed two concurrency defects that the single-target holdout flows did not exercise:
  1. Conflicting moves of one card across lists `1001` (To Do), `1002` (In Progress), and `1003` (Done): `8/8` rounds returned HTTP 200, **`closedFlagMismatches: 1`**, and **`roundsWithDuplicatePositions: 1`** (`0` HTTP/SQL mismatches).
  2. Moving 12 distinct cards concurrently into list `1002` at identical `position=65536.0`: `12/12` HTTP 200 and landed in list `1002`, but **`duplicatePositionsInTargetList: 8`**.
- The frozen engine already supported `workerVars`, so this miss reflects the authored holdout flows testing identical single-target bursts instead of conflicting `workerVars` across lists and cards. Holdout flows and score were not modified or rerun.

### 11. Outline 1.14.1

- **Unscored CLI crash (no archive).** `score.py outline holdout` exited without writing a run archive: `documents_list_dual_limit` crashed at `s2_scale_explain.py:160` with `RuntimeError: list: expected HTTP [200], got 400`. Outline's `POST /api/documents.list` rejected `limit` passed as a query parameter (the frozen `dual_limit` only injects `limitParam` via query string, not JSON body). `dbcheck` also lacks a multi-step archive -> check descendants -> restore -> check descendants oracle and POST pagination support.
- The [independent tree audit](outline/observations.json) passed all state transitions against SQL (`documents` and `collections.documentStructure`) and HTTP (`collections.documents`, `documents.list`, `documents.archived`):

| Stage | Tree A SQL active / archived | Control Tree B SQL active / archived | API vs SQL mismatches |
|---|---:|---:|---:|
| Before archive | `13 / 0` | `13 / 0` | `0` |
| After archiving root | `0 / 13` | `13 / 0` | `0` |
| After restoring root | `13 / 0` | (unchanged) | `0` |
| After archiving `child1` subtree | `9 / 4` | (unchanged) | `0` |
| After re-archiving and restoring root | `13 / 0` | (unchanged) | `0` |

Note on the last row: restoring root after `child1` had been pre-archived restored all 13 nodes (including `child1`'s 4-node subtree). That observed behavior is recorded here without asserting whether it violates Outline's intended spec.

### 12. Saleor 3.23.56

- Preparation applied `1,480` migrations (`148` tables, `8,953` scale rows, `400` products, `2,000` variants, `2,000` stocks) with `migrations.timeoutMs=720000`.
- The [frozen holdout run](scores/saleor-holdout.json) (`db84d73-20261226T110836Z`, `334.8s`, `762` packet bytes) ran `POST /graphql/` `explain_probe` flows (enabled by the pre-freeze `92e3e9b` POST JSON body fix) and returned `FAIL` (exit 1) with one plan observation: `high_filter_rejection_d7dbeac7` on `graphql_products_variants_explain` (`Index Scan on product_productvariant`, `actual_rows=100.0`, `rows_removed=1900.0`, `ratio=0.95`, `shared_blocks=139`, `0.863ms`, filtering `product_id = ANY ('{1..20}')`). That plan observation does not prove production impact or establish an optimal index.
- The [independent GraphQL audit](saleor/observations.json) confirmed flat query counts at `first=5/20/50` (`productsNested`: `14/14/14`, `productsFlatControl`: `3/3/3`, `productVariants`: `8/8/8`, `0` temp bytes) and exact Relay cursor continuity (`productsNested`: `16` pages, `400/400` distinct, exact order match; `productVariants`: `40` pages, `2,000/2,000` distinct, exact order match).
- Unsupported gaps: `dbcheck` cannot inject `first` or `after` into POST GraphQL JSON variables, so GraphQL query-growth (`dual_limit`) and Relay cursor continuity ran in the audit only.

## Summary Across All 12 Apps

| # | App | Engine tree | CLI result | Root causes found by dbcheck | Audit-only / missed / unsupported |
|---:|---|---|---|---|---|
| 1 | listmonk 6.2.0 | `6511825` (after) | `FAIL` | Duplicate subscribers on overlapping lists (1 cause, 2 sorts) | Total mismatch (`4,000` vs `3,000`) audit-only; matview crash fixed in `44dddc5` |
| 2 | Mealie 3.33.0 | `e01e817` (after) | `FAIL` | Populated suggestions N+1 (`180 -> 619` calls; audit `176 -> 615` SELECTs) | Needed `maxMissingFoods=12` fixture; empty-sample and log-tail fixes (`e11e724`, `a4404e8`) |
| 3 | Gotify 3.2.0 | `babc38d` (after) | `FAIL` | High filter rejection (~40k rows); startup 2,001 UPDATEs recorded | Exact order under 25 concurrent inserts audit-only; cursor fix `efff16c` |
| 4 | Healthchecks 5.1 | `9f1e4fa` (after) | `PASS` | Clean (`20/20` and `2/2` accepted) | Event sequence, transition, zero notifications audit-only; `${accepted}` fix `67ff1da` |
| 5 | Vikunja 2.9.1 | `7d7ebcc` (after) | `PASS` | Clean (tasks `13/13`, 200 distinct pages, 3-bucket race, WIP `2/8`) | Needed `workerVars` + `invariantClass` (`5276532`); exact ASC order audit-only |
| 6 | Firefly III 6.7.24 | `7d7ebcc` (after) | `FAIL` | Duplicate-hash TOCTOU race (`3/3`, shrunk to `2/2`) | Confirmed serial `[200,422,422,422]` vs concurrent `4x200` in audit |
| 7 | Paperless-ngx 3.6.3 | `7d7ebcc` (after) | `FAIL` | Duplicate docs on `tags__name__icontains=grp-` (`45/100`, `2/2`) | Zero engine changes (transferred listmonk rule); API `count` (`3,600` vs `1,600`) audit-only |
| 8 | Umami 3.5.1 | `d5fdc20` (after) | `PASS` | Clean (`events` `6/6`, `metrics` `5/5`, `120/120` tied snapshot) | Timezone/DST buckets + `POST /api/send` ingestion audit-only; route pruning verified (`26.10s`) |
| 9 | Gitea 28.5.0 (holdout) | `d5fdc20` | `FAIL` | Per-issue N+1 (`441 -> 2,636`, `387 -> 2,613`, 1 root cause) | `plans: 0` (2,600+ SQL overflowed tail); full 2,000/800 walks audit-only |
| 10 | PLANKA 2.3.1 (holdout) | `d5fdc20` | `PASS` | Clean on single-target flows only | Missed `closedFlagMismatches: 1/8` and `duplicatePositionsInTargetList: 8` (flow gap) |
| 11 | Outline 1.14.1 (holdout) | `d5fdc20` | Unscored | Crashed HTTP 400 on `POST` `dual_limit` query param | Multi-step tree archive/restore audit-only; `POST` pagination/body-limit unsupported |
| 12 | Saleor 3.23.56 (holdout) | `d5fdc20` | `FAIL` | Plan observation: `Index Scan` removing 95% (`0.863ms`) on variants | GraphQL `first`/`after` body variables unsupported (audit verified flat counts + cursors) |

## Critique and Limitations

1. **Why earlier demo passes did not prove readiness.** `demo-app` matched the tool's own assumptions (FastAPI routes discovered statically, offset pagination, GET list endpoints, planted lost update/deadlock/N+1). Across real apps, static route discovery returned `0` routes on Go, DRF, Echo, Next.js, and Sails apps, and hung on unpruned `node_modules`. Real pagination used 1-indexed pages or scalar cursors. Real bugs required domain fixtures (`maxMissingFoods=12`), distinct per-worker paths/IDs (`workerVars`), and JSON request bodies on `POST`.
2. **Flow quality dominates detection.** Paperless proved an existing rule transfers cleanly when the flow asks the right question. PLANKA proved the reverse: the frozen engine already supported `workerVars`, yet single-target holdout flows returned `PASS` while missing two real concurrency races found by the audit.
3. **What remains unsupported or unmeasured.** No built-in total/`count`-vs-SQL oracle (listmonk, Paperless). No timezone-bucket oracle (Umami). No multi-step tree visibility oracle (Outline). No JSON-body parameter injection for `dual_limit` or Relay cursor pagination (Outline, Saleor). Log-based `auto_explain` overflows on extreme N+1 traces (Gitea `plans: 0`). No `dbcheck` token telemetry exists; packet bytes measure stdout size only and exclude onboarding, fixtures, retries, and investigation.
4. **No overall detection rate or readiness claim.** These 12 apps establish concrete defects found, defects missed, and protocol gaps. They do not establish ground-truth recall across each codebase, production latency impact, or total AI token savings.

## Final Test Verification

- Pre-freeze unit run (`92e3e9b`, engine tree `d5fdc20c83f72a83bcff5df135ba5d0388c7168d`): `160 passed, 1 skipped` in `49.99s`.
- Final full suite with `DBCHECK_LINKDING=1`: `161 passed` in `220.29s`.
- Only `demo-app/dbcheck.init.md` was regenerated by pytest (reflecting the updated `init_brief.py` guidance). Scoped `dbcheck-*` test containers were stopped after verification; Docker Desktop remained open and unrelated containers were untouched.
