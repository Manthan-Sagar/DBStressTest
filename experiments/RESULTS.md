# dbcheck field trials

## How to read the results

Each experiment uses a pinned application, synthetic records, local HTTP and a disposable PostgreSQL database. A pass covers only the requests and assertions listed for that fixture. A failed launch, rejected request or unsupported check gets no score. A query plan can establish temporary I/O or filtering but cannot establish the best production index.

The independent checks use application responses and database observations outside the detector. They can share fixture setup. This is an engineering feedback loop. Changes go into code, tests and reusable flows. No model weights change.

Run `python experiments/score.py NAME after` from the project root with a prepared sibling checkout named `dbcheck-NAME`. The [recorder](score.py) checks for a clean engine, checks the target revision and requires a fresh CLI packet pointing to a run archive. Each score records the Git tree for the engine directory so unrelated fixture commits do not change its identity. Packet bytes measure stdout size. They exclude setup, manual investigation and retries, and cannot establish token savings.

## Regression controls outside the twelve

### Miniflux 2.3.7

[Independent measurements](miniflux/REPORT.md) showed identical temporary files on two list endpoints and none on the unread filter. The old detector named a parent node because PostgreSQL includes child I/O in parent counters. Commit `a4f4fab` subtracts immediate child counters to attribute writes and preserves total I/O. The same change records unmeasured SQL counters as null for concurrent star toggles.

Run `61f750b-20261226T050559Z` found both writers but also suggested a missing index on a scan returning 20,001 of 60,000 entries. The scan alone does not support that conclusion. Commit `4311795` requires a large scan and a high rejection ratio for that suggestion. Run `61f750b-20261226T050858Z` reported exactly the two spills. Both identified WindowAgg writing 1,951 blocks. These two alerts represent one shared query pattern.
