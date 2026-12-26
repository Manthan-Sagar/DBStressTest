# dbcheck Benchmark Handoff

Updated: 2026-12-26 (IST). Primary lead: Gemini Helium (xhigh). No Astra workers.

## Constraints
- Local disposable PostgreSQL 16 via Docker Desktop (`127.0.0.1` only). Keep Docker Desktop open. Never stop unrelated containers.
- Base conda Python (`C:/Users/manth/anaconda3/python`). Serial live runs to stay within memory.
- No upstream edits, no real user data/external integrations, no secret commits, no pushes, no marker bypass.
- Scoped commits only (`git commit --only -- ...`). Keep sibling `../dbcheck-NAME` configs and tokens untracked.

## Frozen Engine Checkpoint (DO NOT EDIT `dbcheck/` DURING HOLDOUTS)
- Freeze commit: `92e3e9b`
- Frozen `HEAD:dbcheck` tree: `d5fdc20c83f72a83bcff5df135ba5d0388c7168d`
- Full unit tests at freeze: `160 passed, 1 skipped` in `49.99s` (excluding opt-in `DBCHECK_LINKDING=1`).
- Key engine fixes landed before freeze: `44dddc5`, `a4f4fab`, `4311795`, `6511825`, `e11e724`, `e01e817`, `a4404e8`, `784b417`, `efff16c`, `411d152`, `67ff1da`, `5276532`, `92e3e9b`.

## Completed Apps 1-8 + Controls
- Controls: Linkding (`776461c`), Miniflux (`a4f4fab`, `4311795`, `scores/miniflux-control.json`).
- 1 listmonk 6.2.0 (`scores/listmonk-before.json`, `scores/listmonk-after.json`): duplicate subscribers across overlapping lists (20/30 distinct, 10 dupes x 2 sorts, 1 root cause); clean single-list controls.
- 2 Mealie 3.33.0 (`scores/mealie-before.json`, `scores/mealie-after.json`): empty suggestions caught as inconclusive; populated `maxMissingFoods=12` caught N+1 (180 -> 619 calls; audit 176 -> 615 SELECTs).
- 3 Gotify 3.2.0 (`scores/gotify-before.json`, `scores/gotify-after.json`): cursor traversal 100x200=20,000 unique; high filter rejection ~40k rows on app history; startup plugin loop (2,001 app UPDATEs).
- 4 Healthchecks 5.1 (`scores/healthchecks-before.json`, `scores/healthchecks-after.json`): dynamic `${accepted}` passed 20/20 and 2/2 bursts; marker guard fixed.
- 5 Vikunja 2.9.1 (`scores/vikunja-before.json`, `scores/vikunja-after.json`): board `explain_probe` 20q, tasks `dual_limit` 13/13, 4x50=200 distinct pages, 8 same-bucket moves, 3 conflicting bucket moves (`done` iff bucket 3), WIP cap 2/8 accepted (6 HTTP 412).
- 6 Firefly III 6.7.24 (`scores/firefly-before.json`, `scores/firefly-after.json`, `firefly/observations.json`): `transfer_same_key_burst` passed 4/4 invariants; `firefly_duplicate_hash` caught TOCTOU race (`invariant_violation_a9dcdaf0`, `3/3`, shrunk to 2/2). Audit confirmed sequential `[200, 422, 422, 422]` (1 journal) vs 3x concurrent `[200, 200, 200, 200]` (4 journals, 1 distinct hash, `-20/+20`).
- 7 Paperless-ngx 3.6.3 (`scores/paperless-before.json`, `scores/paperless-after.json`): 7 doc queries 16/16 SQL, tags 9/9; numbered pagination rule transferred with zero engine changes (`pagination_overlap_d3edfd40`, `2/2`, 45/100 distinct on `tags__name__icontains=grp-`; 4 clean controls 100/100).
- 8 Umami 3.5.1 (`scores/umami-before.json`, `scores/umami-after.json`, `umami/observations.json`): `discover_routes` pruned in 26.10s (was >8 min); `events` 6/6, `metrics` 5/5, `events_tied_pages` 120/120 unique; audit matched 8 timezone/DST windows and 3 live `POST /api/send` events.

## Remaining: Holdouts 9-12 (All Scored on Frozen Tree `d5fdc20c83f72a83bcff5df135ba5d0388c7168d`)
- 9 Gitea v28.5.0: prepared (`dbcheck-gitea-pg16` exited, start before run). Run `score.py gitea holdout` + `experiments/gitea/audit.py`.
- 10 PLANKA v2.3.1: config/init/flows exist; run `experiments/planka/smoke.py`, then `score.py planka holdout` + `experiments/planka/audit.py`.
- 11 Outline v1.14.1: prepared (`dbcheck-outline-pg16` and `dbcheck-outline-redis` exited, restart before run). Run `score.py outline holdout` + `experiments/outline/audit.py`.
- 12 Saleor 3.23.56: `.dbcheck/saleor-local.json` exists; write config (`migrations.timeoutMs=720000`), run `smoke.py` + `write_flows`, then `score.py saleor holdout` + `experiments/saleor/audit.py` + `target.py stop`.
- Finalize: full `pytest` (incl `DBCHECK_LINKDING=1` if sibling ready), write full findings/gaps/comparison in `experiments/RESULTS.md`, stop scoped test containers, commit.
