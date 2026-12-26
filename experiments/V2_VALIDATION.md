# V2 Validation (`feat/v2-detectors` vs `main`)

`feat/v2-detectors` commit `4cbff47` (`HEAD:dbcheck` tree `ff22dfc5a19f92e4253028e7abe695549871afcd`) ran the same three validation stages previously run on `main` frozen v1 (`92e3e9b`, tree `d5fdc20c83f72a83bcff5df135ba5d0388c7168d`) and `main` post-fix (`4b7c03d`, tree `2c13fe12a95ad0a0790c3f0d0d991480b6f74a9e`). Zero edits were made to `dbcheck/` during the five blind app runs or the paired token eval.

`pytest` on `feat/v2-detectors`: `172 passed, 1 skipped in 32.44s` (including 6 new tests in [test_v2_features.py](../tests/test_v2_features.py)). `main` remains untouched at `4b7c03d`.

## Side-by-Side Summary

| Stage | `main` v1 frozen (`d5fdc20`) | `main` post-fix (`4b7c03d`) | `feat/v2-detectors` (`ff22dfc`) |
|---|---|---|---|
| Mutation suite (8 bugs, 4 controls) | `3/8` TP, `0/4` FP | `6/8` TP, `0/4` FP | **`8/8` TP, `0/4` FP** ([results.json](mutation_suite/results.json)) |
| Blind real apps | 3 apps (`Shlink`, `Memos`, `Fider`): `1` automated FAIL (`Shlink` N+1), `2` PASS | not re-run | 5 new apps (`PostgREST`, `Gatus`, `Zipline`, `Directus`, `Wakapi`): `1` automated FAIL (`PostgREST` seq scan), `4` PASS, `0` engine crashes, `18` `UNIQUE_NULLS_DISTINCT` + `57` `UNINDEXED_FK` lints |
| Live paired eval (`gemini-helium-xhigh`) | `Shlink`: cold `1/1` (`+16.7%` uncached vs AI only), warm `1/1` (`N*=2`, `3.0x` fewer uncached) | not re-run | `Wakapi`: cold `4/4` (`-13.6%` uncached vs AI only via manual follow-up), warm **`0/4`** (`9.6x` fewer uncached, `34.8x` incl. cache) |

## Stage 1: Five New Blind Apps (Tree `ff22dfc`)

All five images ran from pinned digests with minimal sibling repos containing `version.txt` only (no app source clones). Flows were authored from public API docs and live `dbcheck init` output before auditing. Note: PostgREST is a schema-driven REST server using a standard blog schema (`authors`, `articles`, `tags`, `article_tags`, `comments`) rather than opinionated app migrations.

| App | Version / Image digest | `dbcheck` scorecard | v2 features exercised | Schema lints (`init`) | Independent HTTP+SQL audit |
|---|---|---|---|---|---|
| PostgREST | `18.0` (`sha256:69ce4e10...`) | `FAIL` ([v2-postgrest-holdout.json](scores/v2-postgrest-holdout.json), `990` bytes, `10.9s`): caught `seq_scan_missing_index_0a704843` (`Seq Scan on comments`, `rows_removed=7,996,000`, `ratio=1.0`, `shared_blocks=68,000`, `p50=350.78ms`). | `openapiUrl` + `openapiFile` (`29` routes each), `expectedIdsSql`, `resultsPath: "$"`, `auto_explain` | `1` `UNIQUE_NULLS_DISTINCT`, `3` `UNINDEXED_FK` | Confirmed `539.7ms` with `comments(id)` vs `67.6ms` without (`8.0x` slowdown). `tiedWithTiebreaker` `200/200` exact, `tiedWithoutTiebreaker` `195/200` distinct. `tagInnerFilter` `200/200`. `Content-Range: 0-0/2000`. `dupEmailRace` `[201, 409x7]`, `nullEmailInsert` `[201x6]` (live proof of `authors.email` lint). |
| Gatus | `rev=631e9090` (`sha256:380c038d...`) | `PASS` ([v2-gatus-holdout.json](scores/v2-gatus-holdout.json), `178` bytes, `9.5s`). Startup probe logged `2,109` queries (`DELETE ONLY`, `1,998` calls). Bursts `10/10` and `8/8` (`0` violations). | `workerVars` (`success=true/false`), `${accepted}` counter invariants | `2` `UNIQUE_NULLS_DISTINCT`, `1` `UNINDEXED_FK` (`endpoint_events.endpoint_id`) | Confirmed startup pruned 18 unconfigured seeded endpoints row by row (`21 -> 3` endpoints, `1999 -> 2` results, `2000 -> 3` conditions, `182 -> 2` events). `3x10` concurrent pushes (`15` true, `15` false): `resultsCount=30`, `resultsSuccess=15`, `uptimeTotal=30`, `uptimeSuccess=15`, `uptimeTotalResponseTime=750`, `eventsCount=28`. |
| Zipline | `4.8.5`, `dffa3fb` (`sha256:e2628430...`) | `PASS` ([v2-zipline-holdout.json](scores/v2-zipline-holdout.json), `182` bytes, `21.8s`). `files_dual_limit`: `4 -> 4` SQL (`slope=0.0`, `4` plans). `files_tied_pages`: `100/100`. `urls_dup_vanity_burst`: `1/10` accepted (`0` violations). | `auto_explain`, `pageParam` + `uniqueIds`, `UNIQUE_NULLS_DISTINCT` lint on `Url.(code, vanity)` | `4` `UNIQUE_NULLS_DISTINCT`, `3` `UNINDEXED_FK` | `filesPagination`: `250/250` distinct, exact `createdAt DESC, id DESC` match, `total=2000`, `pages=80`. `5x10` concurrent duplicate vanity bursts all returned `[200, 400x9]` with `1` row each (`duplicateVanityRaceTriggered: false`). `/api/stats` matched seeded DB exactly. |
| Directus | `12.8.0`, `a7420163` (`sha256:6bb943bd...`) | `PASS` ([v2-directus-holdout.json](scores/v2-directus-holdout.json), `183` bytes, `39.3s`). REST embed `5 -> 5` SQL (`5` plans), GraphQL `3 -> 3` SQL (`3` plans), REST/M2M/GraphQL pages `100/100`, `tags_dup_slug_burst`: `1/8` accepted. | `openapiFile` (`164` routes from `/server/specs/oas`), `limitBodyPath: "variables.l"`, `pageBodyPath: "variables.p"`, `totalPath`+`totalSql`, `expectedIdsSql` (incl. GraphQL `ID` strings vs PG `int`s) | `6` `UNIQUE_NULLS_DISTINCT`, `50` `UNINDEXED_FK` (`47` system + `3` CMS tables) | `restTiedPages` `200/200` exact (`apiTotal=2000`), `restM2mFilter` `200/200` exact (`apiFilterCount=600`), `restTiedNoTiebreaker` `195/200` distinct, `graphqlTiedPages` `100/100` exact (`idTypes=["str"]`), `dupTagSlugBurst` `[200, 400x7]`, `1` row. |
| Wakapi | `v2.20.0` (`sha256:aae8ad1f...`) | `PASS` ([v2-wakapi-holdout.json](scores/v2-wakapi-holdout.json), `186` bytes, `24.3s`). Scored from Arm B1's cold-authored flows (`ee4d868`). Startup logged `1,030` GORM queries. Bursts `10/10` identical and `10/10` distinct (`0` violations). | Schema lints surfaced `heartbeats.idx_heartbeats_hash` + `language_mappings.idx_language_mapping_composite` | `5` `UNIQUE_NULLS_DISTINCT`, `0` `UNINDEXED_FK` | Arm A and Arm B1 independently proved 4 runtime bugs `dbcheck` missed: `/summaries` `5q/day` cold (`2q/day` post-durations) N+1, `/projects` UTC midnight cutoff + stale cache, `/stats/last_7_days` `daily_average=110880s` (`>24h/day`) vs `/summaries` `55440s`, and `/summaries` `range.date` set to wall-clock time. Clean controls: `10x-50x` bursts persisted `1` row (identical) and `100%` (distinct), `0` deadlocks. |

Notes on audit observations:
- Gatus's `1,998` startup `DELETE` calls happened because our seed inserted 18 `svc-*` endpoints absent from `config.yaml`; it shows Gatus deletes unconfigured endpoints one row at a time rather than in bulk.
- Zipline's `Url.url_code_vanity_key (code, vanity)` index allows duplicate `vanity` values in raw SQL, yet `5` rounds of `10` concurrent HTTP requests returned `[200, 400x9]` with `1` row each.
- PostgREST's `openapiUrl` returned `29` routes including `/_dbcheck_marker` because `public` grants exposed the marker table to `web_anon`.
- Directus's initial `audit.py` script reported `graphqlTiedPages.exactMatch: false` because it compared GraphQL `ID` strings to PG `int`s; `dbcheck/suites/pagination.py:279` string-normalized both sides and passed. After fixing `audit.py`, Directus re-verified `exactMatch: true`.

## Stage 2: Planted-Bug Mutation Suite (8 Bugs, 4 Clean Controls)

Re-run on clean committed frozen tree `ff22dfc5a19f92e4253028e7abe695549871afcd` ([results.json](mutation_suite/results.json), commit `ce17610`):

- **`tp=8, fn=0, fp=0, controlsClean=4/4`** (up from `3/8` on v1 `d5fdc20` and `6/8` on post-fix `4b7c03d`).
- Newly closed in v2 via `expectedIdsSql`:
  - `cursor_skip_bug`: `pagination_mismatch`
  - `soft_delete_bug`: `pagination_mismatch`
- Existing detections preserved: `deadlock_bug` (`deadlock_40p01`), `debit_bug` (`lost_update`), `redeem_bug` (`invariant_violation`), `search_n1_bug` (`n_plus_one`), `tags_any_bug` (`pagination_overlap`), `wrong_total_bug` (`total_mismatch`).
- Caveat: `expectedIdsSql` requires writing the expected SQL query in `dbcheck.flows.json` once per list endpoint, so those two catches validate the oracle mechanism rather than zero-config detection.

## Stage 3: Live Paired Eval (`wakapi-wakatime-audit`, Tree `ff22dfc`)

Three isolated fresh `self` subagents (`gemini-helium-xhigh`), run serially in randomized even-task order (`B1 cold -> A ai_only -> B2 warm`) with zero workaround hints. Token counts, tool calls, and wall time were summed directly from each subagent's `transcript.jsonl`.

| Task | Arm | Mode | Turns | Tools | Wall time | Uncached (in+out) | Cache read | Total incl. cache | Ground-truth hits | FP |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `shlink-short-urls` (v1 `d5fdc20`) | `ai_only` | `single` | 26 | 22 | `587.0s` | `149,102` | `1,289,949` | `1,439,051` | `1/1` | 0 |
| `shlink-short-urls` (v1 `d5fdc20`) | `ai_plus_dbcheck` | `cold` | 26 | 23 | `543.0s` | `173,933` | `1,265,164` | `1,439,097` | `1/1` | 0 |
| `shlink-short-urls` (v1 `d5fdc20`) | `ai_plus_dbcheck` | `warm` | 5 | 3 | `88.0s` | `50,454` | `48,348` | `98,802` | `1/1` | 0 |
| `wakapi-wakatime-audit` (v2 `ff22dfc`) | `ai_only` | `single` | 29 | 36 | `357.0s` | `304,819` | `3,231,724` | `3,536,543` | `4/4` | 0 |
| `wakapi-wakatime-audit` (v2 `ff22dfc`) | `ai_plus_dbcheck` | `cold` | 34 | 47 | `497.0s` | `263,267` | `3,216,638` | `3,479,905` | `4/4` | 0 |
| `wakapi-wakatime-audit` (v2 `ff22dfc`) | `ai_plus_dbcheck` | `warm` | 6 | 5 | `64.0s` | `31,672` | `70,056` | `101,728` | **`0/4`** | 0 |

Output of `python experiments/eval/compare.py`:
- `shlink-short-urls`: `N*=2` (recall-equivalent: `1/1` vs `1/1`).
- `wakapi-wakatime-audit`: `N*=1` on raw token math (`263,267 < 304,819` cold, `31,672` warm), **not recall-equivalent** because Arm B1 found all 4 runtime bugs via manual follow-up probes after `dbcheck` returned `PASS`, and Arm B2 ran `dbcheck` alone (`0/4` hits on those 4 runtime bugs).

## Honest Trade-offs and Remaining Weaknesses

1. **`singleActiveSession` polling false positives:** `pg_stat_activity` sampling runs at `10ms` intervals around `barrier.set()`. Fast local writes (<1ms) finish between samples, so `singleActiveSession: true` fired on pooled `PostgREST` bursts, `Wakapi` distinct bursts, and mutation-suite `redeem_bug`/`redeem_clean`. Treat it as advisory only.
2. **Schema lint signal-to-noise:** `UNIQUE_NULLS_DISTINCT` catches real gaps (`authors.email`, `heartbeats.hash`, `Url.(code, vanity)`) alongside benign optional nullable columns (`users.email`, `users.api_key`, `UserQuota.userId`). On Directus `12.8.0`, `UNINDEXED_FK` emitted `50` entries (`47` on internal Directus tables).
3. **Cold `GET /projects` warming and `seqScanMinRows=5000`:** In Wakapi, `s2_scale_explain` warmed `/projects` before snapshotting (`queries=0`), and default `scaleRows=2000` stays below `seqScanMinRows=5000`, so the `heartbeats` `Seq Scan` went unreported.
4. **Detector class boundaries:** `dbcheck` v2 reliably catches `dual_limit` N+1 (including POST/GraphQL bodies), pagination overlaps/totals/ordered completeness, short-lived-connection deadlocks, concurrent burst invariants, startup query storms, and unindexed correlated seq scans (`PostgREST`). It does not detect date-window N+1 (`/summaries?start=...&end=...`), UTC cutoff/stale cache bugs (`/projects`), or cross-endpoint JSON arithmetic mismatches (`/stats` vs `/summaries`).
5. **Untested v2 feature in the wild:** `logFile` tailing and `generic_explain` fallback are covered by unit tests ([test_v2_features.py](../tests/test_v2_features.py)) only; none of the five blind apps overflowed `auto_explain` logs or used a file-backed PG log.

## Cleanup and Verification

- All `dbcheck.managed=true` containers removed (`REMAINING_DBCHECK=0`); Docker Desktop kept open and unrelated containers untouched.
- Engine tree verified frozen throughout: `feat/v2-detectors` `HEAD:dbcheck` = `ff22dfc5a19f92e4253028e7abe695549871afcd`, `main:dbcheck` = `2c13fe12a95ad0a0790c3f0d0d991480b6f74a9e`.
- Sibling repos `../dbcheck-v2-{postgrest,gatus,zipline,directus,wakapi,wakapi-eval}` remain outside this git repo (no tokens or generated flows committed).
