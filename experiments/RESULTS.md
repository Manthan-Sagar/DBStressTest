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
