# Independent Generalization Validation (Frozen Engine `d5fdc20`)

All three validation stages ran against frozen commit `92e3e9b` (`HEAD:dbcheck` tree `d5fdc20c83f72a83bcff5df135ba5d0388c7168d`) with zero edits to `dbcheck/`.

## Stage 1: Three Fresh Blind Apps (No Source Code Read Before Scoring)

All three images ran from pinned digests without cloning source code. Flows were written from public API docs and live `dbcheck init` schemas only.

| App | Image digest | `dbcheck` result | Independent HTTP+SQL audit |
|---|---|---|---|
| Shlink `5.2.1` | `sha256:541d6ac3...` | `FAIL` ([blind-shlink-holdout.json](scores/blind-shlink-holdout.json)): caught N+1 `15 -> 105` SQL (`slope=2.0`, `104` plans, Doctrine lazy-load on `tags`/`short_urls_in_tags`). All 3 page checks `100/100`, visits `8/8`, `customSlug` race `1/6`. | Confirmed exact `2q/item` N+1 (`14 -> 44 -> 104`, `visits` `7/7`), totals `1333/1333` & `333/333`, tied walk `250/250`, `customSlug` `[200, 400x5]` (`1` row), concurrent redirects `10/10` (`+10` visits, `+10` counter). |
| Memos `26.11.3` | `sha256:544d36b5...` | `PASS` ([blind-memos-holdout.json](scores/blind-memos-holdout.json)): `10/10` SQL (`10` plans), opaque string `pageToken` cursor `6x25 = 150/150` distinct across tied timestamps. | Confirmed `10/10` SQL and `10x25 = 250/250` distinct (`sqlTotal: 2000`). |
| Fider | `sha256:54146ff7...` | `PASS` ([blind-fider-holdout.json](scores/blind-fider-holdout.json)): `6/6` SQL (`4` plans each), same-user vote `8/8 -> 1` row, multi-user `X-Fider-UserID` `8/8 -> 8` rows. | Confirmed `4/4` SQL, `200/200` distinct recent posts, `5` rounds of `8` concurrent toggles (`0` anomalies, rows in `{0, 1}`), multi-user `8/8 -> 8` rows. |

Notes on setup issues before scoring:
- Shlink's initial run crashed inside frozen `dbcheck`: `flow_executor.py:158` passes `params=[]` to `psycopg`, so SQL invariants containing `LIKE 'race-%'` raise `ProgrammingError: only '%s', '%b', '%t' are allowed as placeholders`. Replaced with `starts_with(short_code, 'race-')` in the flow without editing `dbcheck/`.
- Memos `26.11.3` removed `/api/v1/` (HTTP 410); switched flow path to `/api/memos`.
- Fider's seed left `tenants.cname` as `NULL`, triggering a Go `sql: Scan` HTTP 500; seeded `''`.

## Stage 2: Planted-Bug Mutation Suite (8 Bugs, 4 Clean Controls)

Standalone FastAPI + `psycopg` target ([app.py](mutation_suite/app.py), [results.json](mutation_suite/results.json)): **`tp=3, fn=5, fp=0, controlsClean=4/4`**.

| Endpoint | Ground truth | `dbcheck` result | Root cause of miss |
|---|---|---|---|
| `tags_any_bug` | Missing `DISTINCT` on M2M join | **CAUGHT** (`pagination_overlap`) | n/a |
| `redeem_bug` | Check-then-insert TOCTOU race | **CAUGHT** (`invariant_violation`) | n/a |
| `debit_bug` | Read-modify-write lost update | **CAUGHT** (`lost_update`) | n/a |
| `cursor_skip_bug` | Off-by-one cursor skips 1 row/page | **MISSED** (silent pass) | `pagination.py` checks duplicates, not gaps vs SQL. |
| `deadlock_bug` | Opposite-order `40P01` deadlock | **MISSED** (silent pass) | **Real `dbcheck` bug:** `ERROR: deadlock detected` occurred on PID `941` right between `start` and `end` log markers, but `s1_concurrency.py` snapshots `_session_pids(dsn)` before/after the trial. Per-request connections closed before the second snapshot, so `_logged_deadlock` returned `False` while `expectStatus: [200, 500]` masked HTTP 500. |
| `search_n1_bug` | `POST` JSON-body `limit` N+1 | **MISSED** (inconclusive `10/10`) | `dual_limit` injects `limit` via query string only, never JSON body. |
| `soft_delete_bug` | List leaks soft-deleted rows | **MISSED** (silent pass) | No built-in soft-delete oracle without hand-written SQL invariant. |
| `wrong_total_bug` | API total inflated by `+42` | **MISSED** (silent pass) | No built-in total-vs-SQL oracle. |
| 4 clean controls | `tags_any_clean`, `cursor_clean`, `redeem_clean`, `deadlock_clean` | **4/4 CLEAN** (`0` FP) | n/a |

## Stage 3: Live Paired Eval (`ai_only` vs `ai_plus_dbcheck` on Shlink `5.2.1`)

Three isolated fresh `self` subagents (`gemini-helium-xhigh`), run serially on identical `2,000`-row Shlink `5.2.1` databases. Token counts, tool calls, and wall time were extracted directly from each subagent's `transcript.jsonl`.

| Arm | Mode | Turns | Tool calls | Wall time | Uncached (in+out) | Cache read | Total incl. cache |
|---|---|---:|---:|---:|---:|---:|---:|
| `ai_only` | `single` | 26 | 22 | `587.0s` | `149,102` | `1,289,949` | `1,439,051` |
| `ai_plus_dbcheck` | `cold` | 26 | 23 | `543.0s` | `173,933` | `1,265,164` | `1,439,097` |
| `ai_plus_dbcheck` | `warm` | **5** | **3** | **`88.0s`** | **`50,454`** | **`48,348`** | **`98,802`** |

- **Break-even repeat count `N*`:** **`2` runs** under both uncached (`173,933 + 50,454 = 224,387 < 2 * 149,102 = 298,204`) and total-including-cache (`1,439,097 + 98,802 = 1,537,899 < 2 * 1,439,051 = 2,878,102`).
- **On run 1 (cold), `dbcheck` did NOT save tokens** (`+16.7%` uncached tokens vs `ai_only`, roughly tied including cache).
- **On repeat runs (warm), `dbcheck` cut uncached tokens `3.0x`, total tokens incl. cache `14.6x`, tool calls `7.3x`, and wall time `6.7x`.**
- **Depth trade-off:**
  - All 3 arms caught the `5 + 2*N` N+1 (`15 -> 105` SQL).
  - `ai_only` went deeper into Postgres internals, proving the live overlapping-tx duplicate `(short_code, NULL)` race (missing `NULLS NOT DISTINCT` on `unique_short_code_plus_domain`, masked in HTTP bursts by `WEB_WORKER_NUM=1`), HTTP 500 error mapping on non-null domain conflict, latent missing tie-breaker, and our synthetic seed mismatch in `short_url_visits_counts`.
  - `ai_plus_dbcheck` cold caught the `NULLS NOT DISTINCT` schema gap via SQL invariant and flagged `/visits` `92.5%` filter rejection (`0.083ms`). B2 inherited B1's flow verbatim, including a static schema invariant placed inside a burst flow without `invariantClass: "invariant_violation"` (producing a `lost_update` label with `0/2` 2xx in the minimal repro).
- **Fairness disclosure:** Arm B1's prompt included a 1-line warning to use `starts_with()` instead of `LIKE '%'` to avoid the known `flow_executor.py:158` bug.

## New Bugs Found in Frozen `dbcheck` (`d5fdc20`)

1. `dbcheck/suites/flow_executor.py:158`: passing `ordered=[]` to `psycopg` crashes invariants containing SQL `LIKE '%'` literals.
2. `dbcheck/suites/s1_concurrency.py:196,213`: `_session_pids(dsn)` misses PIDs of short-lived per-request connections that open and close between the `start` and `end` log markers, silently missing real `ERROR: deadlock detected` rows when `expectStatus` allows `500`.

## Verdict

`dbcheck` does generalize on N+1, pagination duplicates, and opaque string cursors (proved on blind Shlink `5.2.1` and Memos `26.11.3`), and delivers strong repeat-run token and time savings (`N*=2` on Shlink). It does **not** beat a strong agent on a one-shot cold audit, and the mutation suite (`3/8` caught, `0/4` false positives) shows clear structural blind spots (`cursor` gaps, short-lived-connection deadlocks, `POST` JSON-body limits, soft deletes, and API totals).
