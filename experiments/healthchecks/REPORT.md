# Healthchecks fixture prep and independent audit

## Setup

Target: [healthchecks/healthchecks v5.1](https://github.com/healthchecks/healthchecks/tree/484ecda4c6e0ff5779ee417811d58ccfb72c9803) running in an isolated `uv` virtualenv (`../dbcheck-healthchecks/.venv`, Python 3.13.9, Django 6.1.4, `psycopg[binary]==3.3.10`, prebuilt Windows wheel for `pycurl==7.49.0`). No Healthchecks source files were modified.

- PostgreSQL: `dbcheck-healthchecks-pg16` (`postgres:16-alpine`, server version `16.16`) on `127.0.0.1:55438`.
- `dbcheck init` ran Django `migrate` via [target.py](target.py), finding 23 tables and 0 auto-discovered routes.
- `schemaHash`: `sha256:fe39e95a1718513633ce711003240b63a02393f5e5f4dc2d6df6c259042a0582`.
- Integrations and delivery disabled in [target.py](target.py): `APPRISE_ENABLED`, `MATTERMOST_ENABLED`, `MSTEAMS_ENABLED`, `OPSGENIE_ENABLED`, `PAGERTREE_ENABLED`, `PD_ENABLED`, `PROMETHEUS_ENABLED`, `ROCKETCHAT_ENABLED`, `SHELL_ENABLED`, `SLACK_ENABLED`, `SPIKE_ENABLED`, `VICTOROPS_ENABLED`, `WEBHOOKS_ENABLED`, `ZULIP_ENABLED`, `INTEGRATIONS_ALLOW_PRIVATE_IPS`, `REGISTRATION_OPEN`, `USE_PAYMENTS`, and `DEBUG` set to `False`; SMTP (`EMAIL_HOST`), S3, StatsD, and external token variables cleared; `sendalerts` is never started; zero `api_channel` rows are seeded; profiles use `reports="off"` and `nag_period=0`.
- Server runner: Django `runserver` (`use_reloader=False`, threaded by default) because Healthchecks' Docker image uses Gunicorn (POSIX-only).
- Synthetic fixture (seeded into `dbcheck_tpl_scale` by `target.py seed`): 2,000 users, 2,000 profiles (`ping_log_limit=100`, `check_limit=10000`), 2,000 projects (project 0 holds a synthetic 32-char hex `api_key` stored only in `../dbcheck-healthchecks/dbcheck.flows.json`), 10,095 checks (100 in project 0 including `parallel-ping-target` `00000000-0000-4000-8000-000000000001` with 0 pings and `history-target` `00000000-0000-4000-8000-000000000002` with 100 retained pings; 5 checks in each other project), 41,060 pings, 0 channels, 0 notifications.

## Configured flows (`../dbcheck-healthchecks/dbcheck.flows.json`)

The scored `dbcheck run` has not been executed yet; parent runs it later sequentially.

- `parallel_ping_burst`: `POST /ping/00000000-0000-4000-8000-000000000001` (`same_key_burst`, `concurrency=20`, resets check/pings/flips in `setupSql`, invariants check `api_check.n_pings = 20` and `COUNT(api_ping) = 20`)
- `checks_list_explain`: `GET /api/v3/checks/` (`explain_probe`)
- `checks_tag_filter_explain`: `GET /api/v3/checks/?tag=local` (`explain_probe`)
- `pings_history_explain`: `GET /api/v3/checks/00000000-0000-4000-8000-000000000002/pings/` (`explain_probe`)
- `flips_explain`: `GET /api/v3/checks/00000000-0000-4000-8000-000000000002/flips/` (`explain_probe`)
- `channels_explain`: `GET /api/v3/channels/` (`explain_probe`)

`dual_limit` and `pagination` are intentionally omitted because these API endpoints accept neither `limit` nor `offset`.

## Independent SQL/HTTP audit

[audit.py](audit.py) cloned `dbcheck_tpl_scale` into `dbcheck_tmp_healthchecks_audit` (dropped afterward), enabled PostgreSQL statement and `auto_explain` logging on the clone only, launched the real Healthchecks app via `target.py serve`, and verified responses directly via HTTP and SQL. Full sanitized output is in [observations.json](observations.json).

| Check | Result |
|---|---|
| `GET /health` | HTTP 200, `OK` |
| Unauthenticated `GET /api/v3/checks/` | HTTP 401 |
| `GET /api/v3/checks/` | HTTP 200, 100 checks, 3 SELECTs, `Index Scan` on `api_check_project_id_2af7b4db` (5 hit blocks, 0.155 ms) |
| `GET /api/v3/checks/?tag=local` | HTTP 200, 21 checks, 3 SELECTs, `Index Scan` on `api_check_project_id_2af7b4db` (`rowsRemovedByFilter=79`, 5 hit blocks, 0.063 ms) |
| `GET /api/v3/checks/...0002/pings/` | HTTP 200, 100 pings, 4 SELECTs, `Index Scan` on `api_ping_owner_id_e4ea931d` plus `Sort`/`Limit` (7 hit blocks, 0.295 ms) |
| `GET /api/v3/checks/...0002/flips/` | HTTP 200, 0 flips, 3 SELECTs |
| `GET /api/v3/channels/` | HTTP 200, 0 channels, 2 SELECTs |
| 20 concurrent `POST /ping/...0001` | 20/20 HTTP 200, `api_check.n_pings=20`, `status="up"`, 20 stored `api_ping` rows with exact sequence `1..20`, 20 returned by API, 1 flip (`new` to `up`), 0 notifications |
| Retention boundary (115 pings, `ping_log_limit=100`) | 115/115 HTTP 200, `api_check.n_pings=115`, 115 rows still stored (`n=1..115`), API returned 100 rows. `Check.prune()` runs at `n_pings % 100 == 0` with `threshold = n_pings - ping_log_limit`, so ping 100 computed `threshold = 0` and deleted nothing; rows 1..100 wait until ping 200. |

No temp disk spills occurred across the audited endpoints.

## Limitations

- `dbcheck` static route discovery missed all Django URL routes (0 discovered).
- Healthchecks' API endpoints do not expose `limit`/`offset` pagination, so `dual_limit` and `pagination` probes do not apply.
- The server runs via Django `runserver` rather than Gunicorn because Gunicorn is POSIX-only.
- `api_key` uses a plain 32-character synthetic hex key (supported by `ProjectManager.for_api_key`) so `SECRET_KEY` can remain ephemeral per process start.
- `dbcheck_tpl_scale` is left seeded on `dbcheck-healthchecks-pg16` (port `55438`); `dbcheck run` will drop and rebuild it when executed.

## Commands

Initial setup (already performed on this machine):

```powershell
git clone --depth 1 --branch v5.1 https://github.com/healthchecks/healthchecks.git ../dbcheck-healthchecks
Push-Location ../dbcheck-healthchecks
uv venv --python C:/Users/manth/anaconda3/python.exe
uv pip install --python .venv/Scripts/python.exe -r requirements.txt "psycopg[binary]==3.3.10"
Pop-Location
python experiments/healthchecks/prepare.py
python experiments/healthchecks/audit.py
```

Scored CLI run (left for parent to run sequentially):

```powershell
python -m dbcheck.cli run --repo ../dbcheck-healthchecks --json
```
