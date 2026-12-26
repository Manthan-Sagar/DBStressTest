# Vikunja v2.9.1 fixture and independent audit

Vikunja v2.9.1 passed all independent PostgreSQL 16.16 concurrency, bucket membership, done-state, and WIP-limit checks. No dbcheck CLI suite run was executed yet; config and flows are staged in `../dbcheck-vikunja` for the parent run.

## Setup

- Upstream repo: `https://github.com/go-vikunja/vikunja.git` pinned at tag `v2.9.1` (commit `69a5f97cf68a876a313444642949f3c3f8d12138`, tag object `84c6e403d114a9e1a52953e4565179f6d86b2973`), cloned to `../dbcheck-vikunja` with zero source patches.
- Official binary: `vikunja-v2.9.1-windows-4.0-amd64.exe-full.zip` (SHA-256 `900b92461d515d6259e3c9045820088c15be72a9e123bc8e2875551dcd4b22eb`), executable `vikunja-v2.9.1-windows-4.0-amd64.exe` (SHA-256 `7191b59a41ad956455f63600b466555bc3475fff241ab77535747ac7d74a4645`).
- Database: dedicated `dbcheck-vikunja-pg16` (`postgres:16-alpine`, PostgreSQL `16.16`) on `127.0.0.1:55439`.
- External integrations disabled in [target.py](target.py): mailer, Sentry, Redis, webhooks, rate limit, Unsplash backgrounds, OpenID, LDAP, CalDAV, link sharing, registration, email reminders, TOTP, user deletion, metrics, audit, autotls, and plugins.
- Synthetic fixture (2,000 tasks across 2 manual Kanban views and 5 buckets, plus `project_ancestors` self-row `(1, 1, 0)` and `project_task_counters.last_index`). Auth uses a synthetic `tk_` API token stored only in local `../dbcheck-vikunja/dbcheck.flows.json` (SHA-256 hash inserted into `api_tokens`).
- `dbcheck init` result: `schemaHash=sha256:0762ad03badc2a66157a01c65c575e491d10808a0a7822be8aa3aa2f59874f07`, 44 tables, 0 auto-discovered routes.

## Independent HTTP + SQL checks

[audit.py](audit.py) created a disposable database (`dbcheck_tmp_vikunja_audit`), ran real Vikunja migrations and synthetic seeding, enabled PostgreSQL `log_statement='all'` and `log_temp_files=0`, launched the official binary via `start_app`, and recorded [observations.json](observations.json).

| Check | Result | Evidence |
|---|---|---|
| Kanban board view (`per_page=5` vs `50`) | Pass | 20 SQL statements at both sizes, 3 buckets returned, 0 temp bytes |
| Flat project tasks (`per_page=5` vs `50`) | Pass | 13 SQL statements at both sizes, 5 vs 50 tasks returned, 0 temp bytes |
| Bucket list (`expand=count`) | Pass | 10 SQL statements, 3 buckets returned, 0 temp bytes |
| Flat task pagination (`page=1..4`, `per_page=50`) | Pass | 200 returned, 200 distinct, exact ASC order match with SQL |
| Single-move done-bucket control | Pass | Bucket 3 (Done) set `done=true`; bucket 1 (To Do) reset `done=false` |
| Concurrent same-task moves (buckets 1, 2, 3) | Pass | 10/10 rounds all HTTP 200; 0 duplicate `task_buckets` rows, 0 HTTP/SQL mismatches, 0 `done` mismatches (final winners: bucket 1=1, 2=6, 3=3) |
| Concurrent 9-task fan-out across buckets 1..3 | Pass | All HTTP 200; 9 SQL rows, exact target buckets, `done` flags, and board view membership |
| Concurrent WIP limit (View 2, Bucket 5 `limit=2`, 8 racers) | Pass | 2 HTTP 200 and 6 HTTP 412 (`code: 10004`); SQL row count is 2 |

`TaskBucket.Update` in `pkg/models/kanban_task_bucket.go` acquires `lockProjectViewsForPositionUpdate` and `lockTaskInView` before calling `checkBucketLimit` and executing `INSERT ... ON CONFLICT (task_id, project_view_id) DO UPDATE SET bucket_id = excluded.bucket_id`.

## Coverage gaps for dbcheck CLI

- Static route discovery found 0 Echo v5 routes, so [prepare.py](prepare.py) declares the API flows manually.
- `dbcheck` pagination mode sends 0-based `offset` and expects a JSON object wrapper, whereas Vikunja uses 1-based `page` / `per_page` and returns a top-level JSON array. `prepare.py` covers list endpoints with `dual_limit` (`limitParam: "per_page"`).
- `same_key_burst` and `deadlock_pair` hit a single URL path per step. Because Vikunja puts `:bucket` in the URL path (`POST /api/v1/projects/:project/views/:view/buckets/:bucket/tasks`), conflicting same-task moves across different buckets and the 8-task WIP-limit race are verified in [audit.py](audit.py).

## Run commands

From `C:\Users\manth\Documents\dbcheck`:

```powershell
python -m dbcheck.cli run --repo ../dbcheck-vikunja --json
python experiments/vikunja/audit.py
```

Note: `audit.py` drops `dbcheck_tmp_vikunja_audit` in its `finally` block. `dbcheck-vikunja-pg16` was stopped after the audit to conserve memory; `dbcheck.cli` and `audit.py` start it automatically via `ensure_postgres`.
