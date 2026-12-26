# Gotify fixture prep and independent audit

## Setup

Target: [gotify/server v3.2.0](https://github.com/gotify/server/tree/f9b1bc6572545ab1aaec99c5d928d7708711233b) (official Windows amd64 release binary, `gotify-windows-amd64.exe.zip`, `sha256:c1da8d76b435777aa6bc3643c31bcec9e6f1152a7fbd397228d0898c9255516d`; embedded `Version: 3.2.0`, `Commit: f9b1bc6572545ab1aaec99c5d928d7708711233b`, `Build Date: 2026-12-04-20:41:00`). Go is not installed on this machine, so the official prebuilt binary was placed in `../dbcheck-gotify/.dbcheck/` without modifying any Gotify source files.

- PostgreSQL: `dbcheck-gotify-pg16` (`postgres:16-alpine`, server version `16.16`) on `127.0.0.1:55437`.
- `dbcheck init` ran Gotify's own startup AutoMigrate via [target.py](target.py) (`migrate` starts `serve`, waits for `GET /health` 200, then stops the process), finding 5 tables (`applications`, `clients`, `messages`, `plugin_confs`, `users`) and 0 auto-discovered Gin routes.
- `schemaHash`: `sha256:fa5605edd62c5c6f524e10cb7a8ce3b79f224747bdc436408917cdd6c5346fb2`.
- Integrations disabled via env vars in [target.py](target.py): `GOTIFY_PLUGINSDIR=""`, `GOTIFY_REGISTRATION=false`, `GOTIFY_MCP_ENABLED=false`, `GOTIFY_OIDC_ENABLED=false`, `GOTIFY_SERVER_SSL_ENABLED=false`, `GOTIFY_CONFIG_FILE` pointed at a nonexistent path.
- Synthetic fixture (seeded into `dbcheck_tpl_scale` by `target.py seed`): 2,000 users (admin id=1 from AutoMigrate plus 1,999 synthetic users), 2,001 applications (user 1 owns apps 1 and 2 with `sort_key` `bytea` values `a0`/`a1`; other users own 1 app each), 1 client for user 1, 60,000 messages (user 1 owns IDs 1..20,000 split 3:1 between apps 1 and 2; other users own IDs 20,001..60,000). Token values stay only in `../dbcheck-gotify/dbcheck.flows.json` and avoid the `gtfy` enhanced-token prefix.

## Configured flows (`../dbcheck-gotify/dbcheck.flows.json`)

The scored `dbcheck run` has not been executed yet; parent runs it later sequentially.

- `messages_all_dual_limit`: `GET /message` (`dual_limit`, `limit=5` vs `50`)
- `messages_app_dual_limit`: `GET /application/1/message` (`dual_limit`, `limit=5` vs `50`)
- `messages_cursor_explain`: `GET /message?limit=50&since=10000` (`explain_probe`)
- `applications_explain`: `GET /application` (`explain_probe`)
- `clients_explain`: `GET /client` (`explain_probe`)
- `create_message_burst`: `POST /message` (`same_key_burst`, `concurrency=10`, invariant `COUNT(*) = 10` for `title = 'burst-probe'`)

`mode: "pagination"` is intentionally omitted because Gotify uses the descending keyset cursor `since` (`messages.id < since`), not numeric offsets.

## Independent SQL/HTTP audit

[audit.py](audit.py) cloned `dbcheck_tpl_scale` into `dbcheck_tmp_gotify_audit` (dropped afterward), enabled PostgreSQL statement and `auto_explain` logging on the clone only, launched the real Gotify binary, and verified responses directly via HTTP and SQL. Full sanitized output is in [observations.json](observations.json).

| Check | Result |
|---|---|
| `GET /health` | HTTP 200, `{"health": "green", "database": "green"}` |
| Unauthenticated `GET /message` | HTTP 401 |
| `GET /application`, `GET /client` | HTTP 200, 2 applications and 1 client |
| `GET /message` (`limit=5` vs `50`) | 2 SELECTs at both limits (no N+1). At `limit=5`: backward `Index Scan` on `idx_messages_id` returning 40,006 rows (1,708 hit blocks, 29.65 ms). At `limit=50`: `Seq Scan` on `messages` (60,000 rows) plus `Sort` (2,228 hit blocks, 25.69 ms). No temp disk spills. |
| `GET /application/1/message` (`limit=5` vs `50`) | 3 SELECTs at both limits (no N+1). Backward `Index Scan` on `idx_messages_id` with `rowsRemovedByFilter=40002` at `limit=5` (6 returned) and `40017` at `limit=50` (51 returned). `messages` has no index on `application_id` and carries a redundant `idx_messages_id` beside `messages_pkey`. |
| High-water-mark cursor walk with 25 concurrent `POST /message` writes | Walked from `since=20001` (`hwm+1`) following `paging.next` across 100 pages of 200: 20,000/20,000 distinct IDs matched SQL exactly in descending order, 0 leaked above HWM, and all 25 concurrent writes persisted strictly above HWM. |
| Naive offset values passed to `since` (`0, 10, 20`) vs `paging.next` | Naive `since=0, 10, 20` returned `[20000..19991]`, `[9..1]`, `[19..10]`, skipping user 1's history. Following `paging.next` returned `[20000..19991]`, `[19990..19981]`, `[19980..19971]`. |
| 10 concurrent `POST /message` burst | 10/10 HTTP 200, 10 distinct IDs, 10 rows persisted in SQL. |

## Limitations

- `dbcheck` static route discovery missed all Gin routes (0 discovered).
- `dbcheck`'s `pagination` detector assumes numeric `offset`, so Gotify's `since` cursor walk under concurrent writes cannot be expressed in `dbcheck.flows.json` and is checked only by [audit.py](audit.py).
- Gotify lacks a standalone migrate flag, so `target.py migrate` briefly boots the HTTP server until `/health` returns 200.
- `last_used` on seeded client/app rows is set to `now()` at seed time to match warmed steady state (Gotify updates `last_used` only once every 5 minutes).
- `dbcheck_tpl_scale` is left seeded on `dbcheck-gotify-pg16` (port `55437`); `dbcheck run` will drop and rebuild it when executed.

## Commands

Initial setup (already performed on this machine):

```powershell
git clone --depth 1 --branch v3.2.0 https://github.com/gotify/server.git ../dbcheck-gotify
# Download gotify-windows-amd64.exe.zip from release v3.2.0 and extract into ../dbcheck-gotify/.dbcheck/
python experiments/gotify/prepare.py
python experiments/gotify/audit.py
```

Scored CLI run (left for parent to run sequentially):

```powershell
python -m dbcheck.cli run --repo ../dbcheck-gotify --json
```
