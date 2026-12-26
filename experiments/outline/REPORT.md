# Outline holdout fixture prep

No `dbcheck run`, scored workload execution, or behavioral finding has been run yet. This document records fixture setup, smoke checks, unsupported `dbcheck` features, and the audit script prepared for post-freeze execution.

## Setup

- Target: [outline/outline v1.14.1](https://github.com/outline/outline/tree/6172afe9824a23a953f1622ab20aaaae26f31b7d) (`6172afe9824a23a953f1622ab20aaaae26f31b7d`), unmodified checkout at `../dbcheck-outline`.
- Runtime image: `outlinewiki/outline:1.14.1` (`sha256:72281a2664d5128729f28c649595a3f32e3910db272b5c97da3389e759958c87`), avoiding local Yarn/native Linux builds on Windows.
- PostgreSQL: `dbcheck-outline-pg16` (`postgres:16-alpine`, `16.16`) on `127.0.0.1:55445`, label `dbcheck.managed=true`.
- Redis: dedicated `dbcheck-outline-redis` (`redis:latest`, persistence disabled with `--save "" --appendonly no`) on `127.0.0.1:56380`, attached with `dbcheck-outline-pg16` to dedicated bridge network `dbcheck-outline-net`.
- App container: ephemeral `dbcheck-outline-app` (`--rm`, single `SERVICES=web` worker with `WEB_CONCURRENCY=1`, flushed Redis per launch).
- Local secrets: generated into `../dbcheck-outline/dbcheck.local.json` (`secretKey`, `utilsSecret`, `apiKey` in `ol_api_<38 alnum>` format). Only the SHA-256 `hash` and `last4` are inserted into `"apiKeys"`. No credentials are committed in this repository.
- External integrations disabled in [target.py](target.py): `ENABLE_UPDATES=false`, `TELEMETRY=false`, `RATE_LIMITER_ENABLED=false`, `FORCE_HTTPS=false`, `PROXY_HEADERS_TRUSTED=false`, `FILE_STORAGE=local` (`/tmp/outline-data`), and no SMTP, S3, OAuth/SSO, Sentry, DataDog, Slack, GitHub, Notion, Linear, Asana, Figma, Dropbox, or Iframely env vars set.
- `dbcheck init`: 42 tables (excluding `_dbcheck_marker`), 21 auto-discovered routes (static/auth/discovery routes; multiline Koa RPC routes such as `documents.list`, `documents.archive`, `documents.restore`, and `collections.documents` were missed, and `auth.info` lacked the `/api/` mount prefix).
- `schemaHash`: `sha256:7b973dfb7b96f54fe057486c464ef49d1ec1ab51b1ff40fc79fd07df248ceb65`.

## Synthetic fixture (`dbcheck_tpl_scale`)

Seeded directly via SQL in [target.py](target.py) (`seed`) with valid ProseMirror JSON `content`, markdown `text`, and matching `collections.documentStructure` JSONB:

- 1 team (`00000000-0000-4000-8000-000000000101`), 1 admin user (`00000000-0000-4000-8000-000000000201`), 1 full-scope API key (`00000000-0000-4000-8000-000000000301`).
- 2 collections: `Holdout Trees` (`00000000-0000-4000-8000-000000000401`) and `Scale Docs` (`00000000-0000-4000-8000-000000000402`).
- 2 nested 1-3-9 trees (13 nodes each) in `Holdout Trees`: Tree A root `00000000-0000-4000-8000-000000001000` (target) and Tree B root `00000000-0000-4000-8000-000000002000` (clean control).
- 2,000 flat published documents in `Scale Docs` (`2,026` documents total; `dbcheck` reported `scaleRows=2360`).

## Configured flows (`../dbcheck-outline/dbcheck.flows.json`)

Validated against `FlowsFile` schema; not yet executed.

- `documents_list_explain`: `POST /api/documents.list?limit=50&offset=0` (`explain_probe`, empty body `{}`)
- `documents_list_dual_limit`: `POST /api/documents.list` (`dual_limit`, `limitParam="limit"`, `smallLimit=5`, `largeLimit=50`)
- `documents_archived_explain`: `POST /api/documents.archived?limit=50&offset=0` (`explain_probe`, empty body `{}`)
- `documents_archive_subtree_burst`: `POST /api/documents.archive` (`same_key_burst`, `concurrency=20`, `expectStatus=[200, 403]`, `setupSql` resets Tree A and `documentStructure`, invariant verifies 0 Tree A nodes remain with `"archivedAt" IS NULL`)

## Unsupported or mismatched `dbcheck` features

- `pagination` requires `GET` (`dbcheck/suites/pagination.py:194`), while Outline's RPC API is `POST`-only.
- `explain_probe` and `dual_limit` omit `json=body` on warm-up and latency/`pg_stat_statements` calls (`dbcheck/suites/s2_scale_explain.py:110, 122, 128, 134, 225`), passing `body` only inside `_capture_auto_explain`. Endpoints requiring a JSON body (`documents.info`, `collections.documents`, `documents.archive`, `documents.restore`) cannot use those modes accurately. `documents.list` and `documents.archived` work only because Outline's `coalesceBody` middleware defaults missing bodies to `{}` and `pagination.ts` accepts query params.
- `dbcheck` has no multi-step API-vs-SQL tree visibility assertion mode for archive -> verify descendants hidden -> restore -> verify descendants restored. [audit.py](audit.py) implements that independent check (including a control tree and pre-archived child subtree case) for execution after engine freeze.
- `cascade_delete` sends HTTP `DELETE`, whereas Outline deletes documents via `POST /api/documents.delete`.

## Smoke check results

Executed against a temporary clone (`dbcheck_tmp_outline_smoke`, dropped afterward) without touching scored workloads:

- `GET /_health`: HTTP `200`, `OK`
- Unauthenticated `POST /api/auth.info`: HTTP `401`
- Authenticated `POST /api/auth.info`: HTTP `200`, team `"Local Holdout Workspace"`
- Row counts: `teams=1`, `users=1`, `apiKeys=1`, `collections=2`, `documents=2026`

## Post-freeze commands

```powershell
python -m dbcheck.cli run --repo ../dbcheck-outline --json
python experiments/outline/audit.py
```

`audit.py` is syntax-checked (`py_compile`) only and has not been run.
