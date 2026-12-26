# Gitea holdout fixture prep

Prepared ahead of engine freeze. No `dbcheck run` and no `/issues` workload requests have been executed.

## Setup

Target: [go-gitea/gitea v28.5.0](https://github.com/go-gitea/gitea/tree/e8593fc0200c32cf9a6511de73fe87d93f8fceb2) (official Windows amd64 release binary, `gitea-28.5.0-windows-amd64.exe`, version `gitea version 28.5.0 built with go1.27.5`).

- Binary path: `../dbcheck-gitea/.dbcheck/gitea-28.5.0-windows-amd64.exe`
- `.xz` SHA-256 verified: `09dee9bec370953a9ddda787e1430f4c5f3abd271419af056317fdc8ee26da80`
- `.exe` SHA-256 verified: `e7234d9aacaa93c1802d898eaad750cc28384b71199b4884637df882a170d10f`
- PostgreSQL: `dbcheck-gitea-pg16` (`postgres:16-alpine`, `16.16`) on `127.0.0.1:55443`
- `dbcheck init`: 117 tables, 0 auto-discovered routes
- `schemaHash`: `sha256:2b3f3ca5eef94d99507a4e88fdb20011eb75e5d1e4cb9d3102579e0682bf82c9`
- Credentials: generated API token lives only in untracked `../dbcheck-gitea/dbcheck.flows.json`; `SECRET_KEY` and `INTERNAL_TOKEN` live only in `../dbcheck-gitea/.dbcheck/gitea-data/secrets.json`.
- Disabled integrations in generated `app.ini` ([target.py](target.py)): `[mailer]`, `[actions]`, `[packages]`, `[federation]`, `[oauth2]`, `[openid]`, `[mirror]`, `[cron]`, `DISABLE_SSH=true`, `START_SSH_SERVER=false`, `LFS_START_SERVER=false`, `OFFLINE_MODE=true`, `DISABLE_GRAVATAR=true`, `ENABLE_FEDERATED_AVATAR=false`, `DISABLE_REGISTRATION=true`, `REQUIRE_SIGNIN_VIEW=true`, `DISABLE_GIT_HOOKS=true`, `DISABLE_WEBHOOKS=true`, `ALLOWED_HOST_LIST=loopback`, `ISSUE_INDEXER_TYPE=db`, `REPO_INDEXER_ENABLED=false`.

## Synthetic fixture (`dbcheck_tpl_scale`)

- 1 user (`bench`), 1 PBKDF2-hashed access token (`read:issue,read:repository,read:user`)
- 2 private repositories (`bench/tracker`, `bench/archive`), 6 `repo_unit` rows, 12 labels (6 per repo: `bug`, `backend`, `frontend`, `perf`, `triage`, `docs`)
- 10,000 issues total (`2,000` in `bench/tracker`, `8,000` in `bench/archive`), 27,166 `issue_label` rows
- `bench/tracker`: 1,600 open / 400 closed across 8 timestamp tie buckets of 250 issues each (newest 3 buckets: `1767250800`, `1767247200`, `1767243600`, 250 issues each); 800 open issues carry both `bug` and `backend`

## Configured flows (`../dbcheck-gitea/dbcheck.flows.json`)

- `issues_all_dual_limit`: `GET /api/v1/repos/bench/tracker/issues?state=all&type=issues` (`dual_limit`, `limitParam: "limit"`, `resultsPath: "$"`, `5` vs `50`)
- `issues_labels_dual_limit`: `GET /api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend` (`dual_limit`, `limitParam: "limit"`, `resultsPath: "$"`, `5` vs `50`)
- `issues_tied_pagination`: `GET /api/v1/repos/bench/tracker/issues?state=all&type=issues` (`pagination`, `pageParam: "page"`, `limitParam: "limit"`, `resultsPath: "$"`, `identity: "id"`, `uniqueIds: true`, `pageSize: 10`, `maxPages: 3`)
- `issues_labels_pagination`: `GET /api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend` (`pagination`, `pageParam: "page"`, `limitParam: "limit"`, `resultsPath: "$"`, `identity: "id"`, `uniqueIds: true`, `pageSize: 10`, `maxPages: 3`)
- `issues_search_explain`: `GET /api/v1/repos/issues/search?state=all&type=issues&labels=bug&limit=50` (`explain_probe`)

## Smoke checks performed

- `GET /api/healthz`: HTTP 200 (`status: "pass"`, `database:ping: "pass"`, `cache:ping: "pass"`)
- Unauthenticated `GET /api/v1/user`: HTTP 403
- Authenticated `GET /api/v1/user`: HTTP 200 (`bench`)
- Authenticated `GET /api/v1/repos/bench/tracker`: HTTP 200 (`bench/tracker`)

## Post-freeze commands

```powershell
python -m dbcheck.cli run --repo ../dbcheck-gitea --json
python experiments/gitea/audit.py
```

[audit.py](audit.py) is syntax-checked only (`py_compile`) and has not been executed.
