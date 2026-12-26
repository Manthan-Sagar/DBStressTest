# dbcheck Benchmark Handoff

Updated: 2026-12-26 (IST). Primary lead: Gemini Helium (xhigh). No Astra workers.

## Constraints
- Local disposable PostgreSQL 16 via Docker Desktop (`127.0.0.1` only). Keep Docker Desktop open. Never stop unrelated containers.
- Base conda Python (`C:/Users/manth/anaconda3/python`).
- Serial live runs to stay within memory.
- No upstream edits, no real user data or external integrations, no secret commits, no pushes, no marker bypass.
- Scoped commits only (`git commit --only -- ...`). Keep sibling `../dbcheck-NAME` generated configs and tokens untracked.
- Freeze engine tree and shared flow patterns after app 8 (Umami), before holdouts 9-12 (Gitea, PLANKA, Outline, Saleor).

## Completed (through commit `9ac377e`)
- Controls: Linkding, Miniflux (`a4f4fab`, `4311795`, `scores/miniflux-control.json`).
- 1 listmonk 6.2.0 (`44dddc5`, `6511825`, `scores/listmonk-before.json`, `scores/listmonk-after.json`).
- 2 Mealie 3.33.0 (`e11e724`, `e01e817`, `a4404e8`, `scores/mealie-before.json`, `scores/mealie-after.json`).
- 3 Gotify 3.2.0 (`784b417`, `efff16c`, `scores/gotify-before.json`, `scores/gotify-after.json`).
- 4 Healthchecks 5.1 (`411d152`, `67ff1da`, `scores/healthchecks-before.json`, `scores/healthchecks-after.json`).
- 5 Vikunja baseline recorded in `experiments/scores/vikunja-before.json` (board dual_limit inconclusive 3/3, flat tasks 5/50 at 13/13 SQL, 8 moves ok).

## Current checkpoint (in progress)
- Pending reviewed engine edits (26/26 targeted pytest passing): route dir pruning (`routes.py`, `django_routes.py`), `workerVars`, `invariantClass`, and `timeoutMs` (`schema.py`, `cli.py`, `init_brief.py`, `s1_concurrency.py`, `tests/test_burst.py`, `tests/test_django_routes.py`).
- Next: commit reviewed engine edits + `vikunja-before.json` + `experiments/vikunja/extend.py`, run `extend.py`, score Vikunja `after`.
- 6 Firefly III (`9ac377e`): prepared; set `timeoutMs=120000` for `before` only, then `prepare.py --after`; run `target.py cleanup` after each run; verify duplicate-transfer race independently.
- 7 Paperless-ngx: prepared; run `before` (dual limits) then `after` (numbered pagination `pageParam=page`, `limitParam=page_size`, `uniqueIds=true`, `pageSize=25`, `maxPages=4` + clean controls).
- 8 Umami (`e091330`): prepared; fix generic S2 POST JSON body on warmup/measurement, test, verify timezone/DST, score `before`/`after`.
- Engine freeze after app 8.
- Holdouts 9-12: Gitea (prepared), Outline (prepared, restart `dbcheck-outline-redis`), PLANKA (uncommitted `smoke.py` to review), Saleor (uncommitted edits + `smoke.py`, ~1430 migrations, >=720s).
- End: full `pytest` (incl `DBCHECK_LINKDING=1` where available), update `experiments/RESULTS.md`, clean scoped temp resources, commit.
