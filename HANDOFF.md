# `dbcheck` Project Handoff

## 1. Goal & One-Line Pitch
Build **`dbcheck`**, a zero-config, language-agnostic **PostgreSQL stress, correctness, and performance-regression verifier** that runs locally against a disposable copy of a repo's PostgreSQL 16 database, finds real app/schema bugs (races, deadlocks, N+1 loops, missing indexes, leaked transactions, boundary/cascade breaks, capacity knees), saves baseline timing logs on every run (even clean passes), and outputs a ~300-token fix ticket for AI coding agents.

## 2. Final Locked Decisions (Supersedes Older TypeScript Notes in the Booklet)

| Decision | Final Choice | Notes |
|---|---|---|
| **Language for `dbcheck`** | **Python** | Supersedes the TypeScript v1 stack inside `DBCHECK_PROTOTYPE_BOOKLET.md`/`.docx`. User is more comfortable building in Python. |
| **Python packages** | `typer`, `pydantic` v2, `psycopg` 3 (`psycopg[binary]`, async + `COPY`), `httpx` (async keep-alive), `sqlglot` or `pglast`, `faker` (`Faker.seed(42)`), `pytest` + `pytest-asyncio`, optional `mcp` Python SDK later | Map 1-to-1 to the TS stack listed in the booklet. |
| **Target app languages** | **Language-agnostic over HTTP + PostgreSQL 16** | `dbcheck` spawns any backend (Python/FastAPI, Node/Express, Java/Spring Boot, Go) as a separate OS process, overrides its DB URL/port env vars, drives it over HTTP, and inspects Postgres directly. |
| **SQL-to-source hooks (`/*file:line*/`)** | **Skip custom per-language hooks in v1** | Report `HTTP endpoint + normalized SQL + EXPLAIN bottleneck + repro`. Add optional standard comment flags later (e.g., Hibernate `use_sql_comments` or Google `sqlcommenter`) only if evals show agents waste turns locating queries. |
| **Workflow** | **Hybrid 3-command contract** | 1. `dbcheck init` (pure code, scans live `pg_catalog` + routes, emits `dbcheck.init.md` + `dbcheck.config.json`).<br>2. AI fills `dbcheck.flows.json` once from `dbcheck.init.md` (cached in repo).<br>3. `dbcheck run` (0 AI tokens, validates coverage, seeds Boundary + Zipf Scale templates, runs stress suites, shrinks races, saves baseline + diffs, outputs ~300-token ticket).<br>4. `dbcheck verify --id=<finding>` / `dbcheck diff`. |
| **Database engine** | **PostgreSQL 16 only in v1** (via Docker Desktop) | Never convert MySQL/SQLite/MongoDB repos into Postgres. Test against a disposable copy of the same engine. |
| **Clean runs** | **Always save timing archive & baseline** | Save `.dbcheck/runs/<sha>-<ts>.json` and diff vs `dbcheck-baseline.json` so clean runs become CI regression baselines (p50/p95/p99, query counts, buffer reads, plan changes, capacity knee). |
| **Demo target app** | **Small FastAPI + `psycopg` 3 app (`demo-app/`)** | Plant 6 deliberate bugs (lost update, `40P01` deadlock, N+1 loop, missing index `Seq Scan`, leaked `idle in transaction`, boundary/cascade wipe) so every suite has an automated test. |
| **OS** | **Windows** | Use `taskkill /PID <pid> /T /F` to kill child process trees cleanly; bind Docker Postgres strictly to `127.0.0.1`. |
| **Hard constraints** | No `.md`-only prompt wrappers, no fake benchmark numbers, strict anti-slop style (see `AGENTS.md`). | All metrics (`[X]`, `[Y]`, `[Z]`) stay unfilled until measured. |

## 3. Files in This Folder
- [HANDOFF.md](./HANDOFF.md): This summary and teaching instructions.
- [DBCHECK_PROTOTYPE_BOOKLET.md](./DBCHECK_PROTOTYPE_BOOKLET.md): Full 16-section prototype specification (read for exact architecture, suites S1–S6, safety fences, `pg_catalog` introspection, Zipf `COPY` seeding, `ddmin` shrinker, baseline diff rules, and ~300-token packet format). Remember: implement the booklet's design in **Python**, not TypeScript.
- [DBCHECK_PROTOTYPE_BOOKLET.docx](./DBCHECK_PROTOTYPE_BOOKLET.docx): Styled Word version of the booklet for the user.
- [High-Depth-AI-Agent-Projects-Dossier.pdf](./High-Depth-AI-Agent-Projects-Dossier.pdf): Background dossier from the earlier 5-agent Gemini Helium (High) swarm debate (explains why earlier ideas like `execmemo`, `ToolVCR`, `eqmut`, and `guarddiff` were killed).
- [AGENTS.md](./AGENTS.md): Communication and anti-slop writing rules.

## 4. Prior Art to Keep in Mind (Verified via Web Search)
Individual slices already exist; `dbcheck`'s gap is combining the end-to-end active loop in one language-agnostic tool:
- **AI Postgres MCP / passive diagnostics:** `crystaldba/postgres-mcp`, `dixitgurv/pg-perf-mcp`, `pgtriage/pgtriage`, `microsoft/postgres-mcp`
- **SQL `EXPLAIN` regression CI:** `boringSQL/regresql`, `andreamazza89/pg-analyze`
- **N+1 CI baseline detection:** `AALXX/QueryDrift` (Node/Prisma), `query-analyzer-spring-boot-starter` (Java/Spring)
- **Concurrency/deadlock proxy:** `alt-f6/pg-interleave` (Rust PG v3, manual scripts)
- **FK-safe / Zipf synthetic seeding:** `AleBrito124356/synthetic-data-factory`, `ff4f/seedgen`, `freakynit/postgre-data-generator`

## 5. How to Work With the User (Important!)
- The user has **not** used PostgreSQL internals, `pg_catalog`, `EXPLAIN ANALYZE`, isolation levels, Docker Postgres tuning, or Z3/Rust before.
- The user explicitly asked to **start from the basics and explain every step clearly as you build** (what each Postgres concept, SQL command, Docker flag, and Python library does before/while adding it).
- Go step by step from Week 1 Day 1 (verify Python, Docker Desktop, and project venv first), build small runnable milestones, and confirm each piece works live on this Windows machine.

## 6. Starting Checklist (Session 1)
1. Read `HANDOFF.md`, `AGENTS.md`, and `DBCHECK_PROTOTYPE_BOOKLET.md`.
2. Check local environment (`python --version`, `docker --version`, `docker info`).
3. Create the Python project structure (`pyproject.toml` or `requirements.txt`, `.venv`, `dbcheck/`, `demo-app/`, `tests/`).
4. **Milestone 1 (teach as you build):** Launch disposable `postgres:16-alpine` on `127.0.0.1:55432` with `pg_stat_statements` + `auto_explain`, explain each flag in plain English, connect via `psycopg` 3, create a tiny `users`/`wallets`/`orders` schema, and inspect it through `pg_catalog`.
5. **Milestone 2:** Implement Kahn's topological sort + Zipf-skewed `COPY` seeding into `dbcheck_tpl_scale` and `CREATE DATABASE ... WITH TEMPLATE` cloning.
6. **Milestone 3:** Build `demo-app/` (FastAPI) with the 6 planted bugs, then build `dbcheck init` + `dbcheck run` Suites S1–S4, S6, `ddmin` shrinker, baseline diffing, and the matched `SKILL.md` benchmark.
