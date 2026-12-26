# dbcheck Benchmark Handoff (Complete)

Updated: 2026-12-26 (IST). Primary lead: Gemini Helium (xhigh). No Astra workers.

## Final Checkpoint
- Frozen engine commit: `92e3e9b`
- Frozen `HEAD:dbcheck` tree: `d5fdc20c83f72a83bcff5df135ba5d0388c7168d` (unchanged across all 4 holdouts)
- Final full `pytest` (`DBCHECK_LINKDING=1`): `161 passed` in `220.29s`
- Full report, evidence table, critique, and limitations: [RESULTS.md](RESULTS.md)
- All 12 benchmark apps plus Linkding and Miniflux controls are complete. No background jobs running. All scoped `dbcheck-*` containers stopped; Docker Desktop left running; no unrelated containers touched.

## Key Outcomes
- **Engine-assisted/flow-found bugs (iterative 1-8):** listmonk duplicate subscribers (`20/30`), Mealie populated suggestions N+1 (`180 -> 619`), Gotify app-history filter rejection (~40k rows) + 2,001 startup UPDATEs, Firefly III duplicate-hash TOCTOU race (`3/3`, shrunk to `2/2`, audit confirmed serial `[200,422,422,422]` vs concurrent `4x200`), Paperless-ngx duplicate docs on `tags__name__icontains=grp-` (`45/100`, `2/2`, zero engine changes).
- **Clean iterative checks (matching audits):** Healthchecks (`20/20` and `2/2`), Vikunja (`13/13`, 200 distinct pages, 3-bucket race, WIP `2/8`), Umami (`6/6`, `5/5`, `120/120` tied snapshot; 8 timezone/DST windows and `POST /api/send` verified in audit).
- **Frozen holdouts (9-12, tree `d5fdc20`):**
  - Gitea: `FAIL` catching per-issue N+1 (`441 -> 2,636`, `387 -> 2,613`; audit `311 -> 2,642`, `447 -> 2,704`; `plans: 0` due to log overflow; full walks `2,000/2,000` and `800/800`).
  - PLANKA: `PASS` on single-target flows only; audit caught `closedFlagMismatches: 1/8` and `duplicatePositionsInTargetList: 8` (flow gap, `workerVars` already existed in frozen engine).
  - Outline: Unscored CLI crash (HTTP 400 on `POST /api/documents.list?limit=5`); audit passed nested archive/restore tree checks (including noting pre-archived child subtree restored with root).
  - Saleor: `FAIL` plan observation (`high_filter_rejection_d7dbeac7`, `Index Scan` removing 95% / `1,900` of `2,000` rows in `0.863ms`); audit confirmed flat GraphQL SQL (`14/14/14`, `3/3/3`, `8/8/8`) and Relay cursors (`400/400`, `2,000/2,000`).

## Open Gaps for Future Work (Not Started)
- Total/`count`-vs-SQL invariant oracle (listmonk, Paperless)
- Timezone/DST bucket oracle (Umami)
- Multi-step tree visibility oracle (Outline)
- JSON-body parameter injection for `dual_limit` and Relay cursor pagination (Outline, Saleor)
- Log-overflow handling on extreme N+1 traces (`pg_stat_statements` top-query plan fallback for Gitea `plans: 0`)
- No pushes were performed; local commits are on `main`.
