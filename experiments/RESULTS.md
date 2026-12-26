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
