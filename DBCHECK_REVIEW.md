# dbcheck review | 25 December 2026

**Use it now to reproduce database bugs in a trusted local app. Keep it out of unattended CI and away from live integrations for now.** The strongest result is the wallet test. Two requests both reported success, yet the account had 100 more than the ledger allowed. I changed one SQL statement in a temporary copy and the same check passed. The original demo still reproduces the bug.

## What it does

[The design](HANDOFF.md) proposes a tool for developers and coding agents to answer a practical question after an app change. Can normal HTTP calls leave the database in a bad state or make it do much more work?

1. [init](dbcheck/cli.py) applies migrations to disposable PostgreSQL, reads its schema and scans source files for likely routes. A person or agent still has to supply [flows](demo-app/dbcheck.flows.json). These describe how to set up a user, which requests to send and what must remain true. PostgreSQL cannot infer the wallet's accounting rule from column types.
2. The [seeder](dbcheck/seed/scale_gen.py) creates small edge cases and a larger dataset where some users have many more records than others. The runner clones a template per suite. This lets a destructive test delete rows without changing the demo source or the other suites' starting data. Flows inside one suite share state.
3. The runner starts the backend, sends HTTP requests and checks balances, query counts, execution plans and open sessions. It [archives results](dbcheck/report/store.py) for offline comparison. A finding is a reason to investigate. Its label alone does not prove a particular fix.

## Evidence from this machine

[Reviewed run](demo-app/.dbcheck/runs/22e7c7d-20261225T164221Z.json) used Docker PostgreSQL 16.16 and conda base. It seeded 42,200 rows and completed in 42.795 seconds. The six planted bug groups yielded seven findings because input failure and cascade deletion are separate checks.

| Probe | What I observed | What it establishes |
|---|---|---|
| Concurrent withdrawal | Two successes, 100 ledger discrepancy, reproduced 3/3 at two requests | The application lost a balance change. |
| Opposite transfers | PostgreSQL deadlock errors in 2/10 pairs | Real lock cycles occurred. The frequency varies by run. |
| Orders list | 8 SQL calls for 5 orders and 53 for 50 | One extra call per extra order in this example. Inspect the repeated query before changing the code. |
| Order search | A sequential scan discarded 7,480 of 8,000 rows in 0.679 ms | An index is worth testing. The scan alone does not prove the endpoint is slow. |
| Invalid promo | Three sessions idle inside transactions, worst 1,458 ms | The error path held connections past the 1,000 ms threshold. |
| Invalid quantity | Four HTTP 500 responses | The endpoint failed to handle those inputs cleanly. |
| User deletion | 92 rows removed across five tables | Review the deletion policy. A large cascade may be intentional. |

Coverage reported 8/8 tables and 8/11 routes. The table figure overstates business coverage. The [cascade probe](dbcheck/suites/s4_boundary_cascade.py) counts rows in every table, and the [coverage calculation](dbcheck/introspect/coverage.py) counts tables with activity. A measurement query can therefore count as a hit. The user lookup, wallet lookup and health route were outside the recorded flows.

The [final rerun](demo-app/.dbcheck/runs/22e7c7d-20261225T164536Z.json) confirmed all seven findings again, including 3/3 withdrawal trials and 5/10 transfer pairs. The full test command `python -m pytest -q --tb=short` passed 16 tests in 82.76 seconds, including [nine new controls](tests/test_evidence.py). Only the three reusable templates remained in PostgreSQL after the run. Run archives are local and may be absent from a fresh checkout.

## What I changed

| Old behavior | Change and practical effect |
|---|---|
| [S1](dbcheck/suites/s1_concurrency.py) treated HTTP 500s, exceptions and unrelated invariant failures as deadlocks. | Docker trials now bracket the request pair with server log markers and match a deadlock error to a session in the test database. A generic failure stops the check as inconclusive. I tried the PostgreSQL counter first and observed it lag a logged deadlock. The existing-server fallback still uses that counter and was not tested live. |
| A burst could be called a lost update on an HTTP error alone. The [shrinker](dbcheck/analyze/shrinker.py) could print 2/3 after only two trials. | A burst now needs a failed SQL rule. All three confirmation trials run, and a smaller one-off failure cannot replace a confirmed result. The search estimates the smallest repeatable request count for the schedules it sampled. |
| [verify](dbcheck/cli.py) could say PASS for a mistyped ID, wrong suite or deleted flow. An unknown suite could run no checks. | The CLI now checks local archives or the saved baseline, validates the matching flow and reruns its suite with just that flow. Keep an archive or baseline when moving to a different checkout. A changed SQL fingerprint can still match the same issue class on that endpoint. A plan check without a plan cannot pass verification. |
| Setup or measured requests could return an unexpected status. [S3](dbcheck/suites/s3_pool_locks.py) silently swallowed observer errors. | The runner checks expected statuses and surfaces failed monitoring, so a rejected request or broken observer cannot silently count as a clean measurement. |
| The boundary probe retried an uncertain POST and could count a connection failure as an HTTP 500. | It asks the server to close each mutation connection, sends each mutation once and lists all failing inputs. Transport failures interrupt the run. |
| Flow URLs and app environment settings could redirect tests. | [Flow validation](dbcheck/config/schema.py) requires local paths. The [launcher](dbcheck/runtime/app_runner.py) rejects overrides of managed database and listener settings. This does not isolate arbitrary app code. |

## The control that matters

I ran the following against the original app and then against a temporary copy with the same flow and saved finding.

~~~powershell
python -m dbcheck.cli verify --repo demo-app --id lost_update_58e170c0
~~~

The original returned FAIL (exit 1) with a 100 discrepancy. In the copy I added FOR UPDATE to the withdrawal's balance read in [app.py](demo-app/app.py). PostgreSQL then makes a competing withdrawal wait for the first transaction before reading that balance. Verification returned PASS (exit 0). That result covers one check on one run. No other planted bug was patched.

## What still limits adoption

1. **External effects are the release blocker.** The app and migration commands execute on the host. A real API key, local configuration file or hard-coded URL can still reach payments, email or webhooks. Use trusted apps with test credentials only. Two concurrent runs also share database names and server settings.
2. **Treat timings as hints.** [S2](dbcheck/suites/s2_scale_explain.py) computes search percentiles from one timed request and list percentiles from three. The [offline diff](dbcheck/report/diff.py) flagged withdrawal p95 at 249.22 ms against 128.41 ms in the [earlier run](demo-app/.dbcheck/runs/nogit-20261225T053752Z.json), although the demo code was unchanged. That comparison cannot identify a slowdown caused by an app change. The demo's 20-request burst is a correctness test with limited timing evidence.
3. **Portability remains unproven.** The HTTP approach is reusable. [Detection](dbcheck/config/detect.py) has FastAPI and Node paths, with a Python fallback. Only the configured FastAPI demo ran here. The scale seed backfill assumes numeric keys and skips composite deferred foreign keys. The demo does not test those limits.
4. **A clean run has a narrow meaning.** Deadlocks depend on scheduling. One clean attempt can miss them. A check can also lose coverage when flows change. The compact packet includes up to eight findings, with no enforced token budget. The archived report is the better audit record.

## Decisions for the owner

**Prioritize outbound isolation.** My recommendation is an opt-in isolated runner with explicitly allowed test services. It changes how projects launch and how they reach dependencies, so I left it for approval. A lighter alternative is a configurable stub for known third-party URLs, which leaves undisclosed destinations reachable.

**Separate performance measurement from correctness tests.** Keep the quick correctness run and collect repeated, warmed samples under comparable conditions before allowing timing failures to block a merge. This costs more runtime. I left the current timing thresholds and CLI workflow in place.

I would defer capacity ramps, network fault injection and source-code hooks until a second, independently built app can reproduce a known defect and pass after a fix. That experiment would test the main unresolved claim about portability.
