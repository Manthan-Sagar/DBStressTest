# `dbcheck` Prototype Engineering Booklet

**Subtitle:** Zero-Config PostgreSQL Stress, Correctness, and Performance-Regression Verifier for AI-Assisted Development  
**Target Stack (v1):** TypeScript + Node.js 22 + Docker / PostgreSQL 16  
**Target OS:** Windows (native Node.js + Docker Desktop) / Linux / macOS  
**Status:** Build-ready prototype specification (no benchmark claims until executed and measured)

---

## Table of Contents

1. [What `dbcheck` Solves & Responsibility Split](#1-what-dbcheck-solves--responsibility-split)
2. [Prior Art, Positioning & Explicit Non-Goals](#2-prior-art-positioning--explicit-non-goals)
3. [Toolchain, Packages & System Requirements](#3-toolchain-packages--system-requirements)
4. [Repository Structure & Module Boundaries](#4-repository-structure--module-boundaries)
5. [End-to-End Execution Flow (3-Command Contract)](#5-end-to-end-execution-flow-3-command-contract)
6. [How `dbcheck` Runs Target Repos, Files & Processes](#6-how-dbcheck-runs-target-repos-files--processes)
7. [Config, Flow Spec & Generated AI Briefing Formats](#7-config-flow-spec--generated-ai-briefing-formats)
8. [Live Schema Introspection & Coverage Audit](#8-live-schema-introspection--coverage-audit)
9. [Synthetic Data Engine (Boundary DB + Skewed Scale DB)](#9-synthetic-data-engine-boundary-db--skewed-scale-db)
10. [The 6 Fault-Finding & Stress Suites](#10-the-6-fault-finding--stress-suites)
11. [Repro Shrinking, Fingerprinting & Noise Control](#11-repro-shrinking-fingerprinting--noise-control)
12. [Timing Archives, Baselines & Regression Diffing](#12-timing-archives-baselines--regression-diffing)
13. [AI Agent Integration & Token-Economics Benchmark](#13-ai-agent-integration--token-economics-benchmark)
14. [Safety Fences, Outbound Isolation & Windows Gotchas](#14-safety-fences-outbound-isolation--windows-gotchas)
15. [6-Week Build Roadmap & Planted-Bug Demo App](#15-6-week-build-roadmap--planted-bug-demo-app)
16. [Interview Defense & Grounded Resume Template](#16-interview-defense--grounded-resume-template)

---

## 1. What `dbcheck` Solves & Responsibility Split

AI coding agents write database code that passes happy-path tests on 3 to 5 clean rows and breaks under real production conditions. Those failures belong to the **app code and schema**, rarely to PostgreSQL itself: Postgres follows the SQL, indexes, locks, and isolation rules the app gave it.

`dbcheck` spins up a disposable copy of the repo's **same** database engine (PostgreSQL 16 in v1), pushes that app+database pair past its limits with six automated stress and fault-finding suites, shrinks every failure to its smallest reproducible trigger, saves a full timing baseline for regression tracking, and emits a ~300-token fix ticket for an AI agent.

### The Core Hybrid Split

Instead of forcing an LLM to guess hidden business rules or write throwaway load scripts, each side handles the work it does best:

| Actor | Owns | Token Cost |
|---|---|---|
| **`dbcheck init` (deterministic code)** | Runs migrations on disposable Postgres, reads `pg_catalog`, scans routes/existing tests, outputs a short schema-grounded briefing (`dbcheck.init.md`). | 0 |
| **AI agent (1 setup turn)** | Reads `dbcheck.init.md` + repo context it already understands, writes `dbcheck.flows.json` (ordered steps, auth, extracted IDs, domain invariants). | 1 small call (cached in repo) |
| **`dbcheck run` (deterministic code)** | Validates spec coverage, seeds Boundary + skewed Scale template DBs, clones DBs per test, runs all 6 stress suites, shrinks races, diffs timings against baseline, writes compact report. | 0 (every future PR) |
| **AI agent (fix turn, only on failures)** | Reads ~300-token failure/regression packet, opens 1 to 2 cited source files, edits code, runs `dbcheck verify --id=<finding>`. | ~3k to 8k tokens (vs ~50k to 130k illustrative baseline) |

### Problems Solved on Clean Runs Too

When zero bugs fail, `dbcheck` writes a permanent baseline (`dbcheck-baseline.json`) capturing latency percentiles (`p50`/`p95`/`p99`), query counts, buffer reads, index usage, peak lock waits, and max sustainable concurrency. Every subsequent commit diffs against that baseline, catching silent performance regressions (such as a newly introduced N+1 loop or dropped index) even when all functional tests stay green.

---

## 2. Prior Art, Positioning & Explicit Non-Goals

| Existing Tool | What It Covers | Gap `dbcheck` Fills |
|---|---|---|
| `k6` / `locust` / `pgbench` | Manual load scripts and raw SQL throughput. | Developers must hand-author scenarios, seed skewed FK data, isolate races, and extract minimal repros. |
| `pg_stat_statements` / `HypoPG` | Passive slow-query stats and hypothetical index checks. | Does not actively trigger deadlocks, lost updates, pool leaks, boundary crashes, or N+1 query bursts. |
| `RESTler` / `Schemathesis` | Automated API fuzzing from OpenAPI specs. | Does not inspect Postgres internals (`EXPLAIN BUFFERS`, `pg_locks`, `idle in transaction`), seed 100k skewed DB rows, or diff query-plan regressions. |
| `pg-interleave` / `Toxiproxy` | Manual-script L7 proxy or blind L4 TCP drops. | Requires hand-written fault scripts and misses pure SQL/ORM bugs that happen on a healthy network. |

### Explicit Non-Goals (Scope Guardrails for v1)

- **No cross-engine translation:** Never copy MySQL, SQLite, or MongoDB apps into PostgreSQL. That produces fake engine-mismatch bugs. v1 supports **PostgreSQL repos only**.
- **No production execution:** Never point `dbcheck` at a staging or production database. Safety fences enforce local disposable instances only.
- **No full custom browser/frontend crawling:** Test HTTP endpoints or repository/service functions directly.
- **No unverified AI magic:** If the repo uses an unparseable `CHECK` constraint, PL/pgSQL trigger, or external payment API without mocks, report an explicit `SKIPPED` or `WARNING` with reason rather than faking a pass.

---

## 3. Toolchain, Packages & System Requirements

### Host Prerequisites

| Requirement | Minimum | Reason |
|---|---|---|
| Node.js | 22 LTS | Native ESM, `--import` loader hooks, built-in `test`/AbortSignal, fast `fetch`. |
| Docker Desktop (or local PG 16) | Docker 24+ / PG 16 | Disposable Postgres 16 container with `pg_stat_statements` and `auto_explain`. |
| RAM / Disk | 4 GB free RAM, 5 GB disk | Scale DB (100k to 250k rows) plus cloned templates and WAL space. |
| Git | 2.35+ | Commit SHA tagging for archived runs and baseline diffs. |

### Core Node.js / TypeScript Dependencies

| Package | Role | Why Pick It |
|---|---|---|
| `typescript` + `tsx` | Language & dev runner | Single language across CLI, hooks, HTTP runner, and TS target apps. |
| `commander` | CLI framework | Clean subcommands (`init`, `run`, `verify`, `diff`, `clean`, `mcp`). |
| `zod` | Spec & report validation | Strictly validates `dbcheck.config.json`, `dbcheck.flows.json`, and output packets with readable errors. |
| `pg` + `pg-copy-streams` | Postgres driver & bulk loader | Direct access to `pg_catalog`, `pg_locks`, `pg_stat_activity`, and fast `COPY FROM STDIN` for 100k+ row seeding. |
| `pg-query-emscripten` or `pgsql-ast-parser` | SQL parsing & fingerprinting | Normalizes SQL queries for deduplication and parses simple `CHECK` expressions cleanly. |
| `@faker-js/faker` | Deterministic realistic values | Seeded PRNG (`faker.seed(42)`) ensures reproducible boundary and scale datasets. |
| `undici` | High-concurrency HTTP client | Controlled keep-alive pooling, connection caps, and tight latency timing for stress ramps. |
| `execa` | Cross-platform process supervisor | Clean stdout/stderr capture, env injection, and Windows process-tree shutdown helpers. |
| `@modelcontextprotocol/sdk` | Optional MCP server | Lets Codex/Claude call `dbcheck_run` / `dbcheck_verify` directly in later milestones. |
| `vitest` | Self-tests | Unit + integration tests against the planted-bug demo app. |

### Disposable PostgreSQL 16 Startup Tuning

Boot Postgres with observability turned **on** and fault timeouts tightened so problems surface quickly rather than hanging:

```yaml
# Managed automatically by dbcheck's Docker launcher (no manual compose needed)
image: postgres:16-alpine
ports:
  - "127.0.0.1:55432:5432"   # loopback only; picks next free port if busy
environment:
  POSTGRES_USER: dbcheck
  POSTGRES_PASSWORD: dbcheck_local_only
  POSTGRES_DB: postgres
command:
  - postgres
  - -c shared_preload_libraries=pg_stat_statements,auto_explain
  - -c pg_stat_statements.track=all
  - -c auto_explain.log_min_duration=250ms
  - -c auto_explain.log_analyze=on
  - -c auto_explain.log_buffers=on
  - -c auto_explain.log_format=json
  - -c deadlock_timeout=200ms          # fast deadlock detection (default 1s)
  - -c log_lock_waits=on
  - -c track_io_timing=on
  - -c max_connections=150             # headroom for limit-stress ramps + observer conn
  - -c shared_buffers=256MB
  - -c work_mem=8MB                    # small enough to expose real disk spills
  - -c wal_level=minimal
  - -c max_wal_senders=0
  - -c fsync=off                       # safe ONLY because container is 100% disposable
  - -c synchronous_commit=off          # speeds up 100k-row seeding; toggle ON for durability checks
```

> **Important flag note:** Turn `synchronous_commit=on` and `fsync=on` back on during **Suite 5 (Chaos/Recovery)** and **Suite 6 (Limit Stress Ramp)** when measuring real disk/WAL throughput bottlenecks; keep them off only while seeding template databases for speed.

---

## 4. Repository Structure & Module Boundaries

```text
dbcheck/
├── package.json
├── tsconfig.json
├── src/
│   ├── cli.ts                        # commander entry: init | run | verify | diff | clean | mcp
│   ├── config/
│   │   ├── schema.ts                 # Zod schemas for dbcheck.config.json & dbcheck.flows.json
│   │   └── detect.ts                 # Auto-detects pkg manager, ORM, migrations, start cmd, health path
│   ├── runtime/
│   │   ├── docker-pg.ts              # Launches/reuses/stops disposable Postgres 16 container
│   │   ├── safety.ts                 # Hard refusal guards against non-disposable / non-local DBs
│   │   ├── template-db.ts            # Builds frozen template DBs & fast CREATE DATABASE TEMPLATE clones
│   │   ├── app-runner.ts             # Spawns target server, waits for readiness, captures ring-buffer logs
│   │   ├── proc-kill.ts              # Windows taskkill /T /F + POSIX process-group cleanup
│   │   ├── outbound-guard.ts         # Mock HTTP server + env proxy blocking real external calls
│   │   └── hooks/
│   │       └── pg-comment-hook.mjs   # Node --import preload injecting /* file:line */ into pg queries
│   ├── introspect/
│   │   ├── pg-catalog.ts             # Reads tables, cols, PK/FK, UNIQUE, CHECK, indexes, triggers
│   │   ├── routes.ts                 # OpenAPI parser + simple Express/Fastify route scanner
│   │   ├── coverage.ts               # Diffs dbcheck.flows.json vs live tables/routes
│   │   └── init-brief.ts             # Renders dbcheck.init.md for the AI agent
│   ├── seed/
│   │   ├── topo.ts                   # Kahn topological sort + nullable-cycle two-pass planner
│   │   ├── boundary-gen.ts           # Adversarial per-type boundary row generators
│   │   ├── scale-gen.ts              # Seeded Zipf-skewed COPY FROM STDIN bulk generator
│   │   └── check-eval.ts             # Bounded parser for simple CHECK constraints
│   ├── suites/
│   │   ├── types.ts                  # Shared Finding, SuiteResult, FlowContext interfaces
│   │   ├── flow-executor.ts          # Executes ordered steps, extracts JSONPath IDs, checks invariants
│   │   ├── s1-concurrency.ts         # Barrier bursts, deadlock pairs, race/conservation checks
│   │   ├── s2-scale-explain.ts       # Dual-limit N+1 detector + EXPLAIN (ANALYZE, BUFFERS, JSON)
│   │   ├── s3-pool-locks.ts          # pg_stat_activity & pg_locks sampler, idle-in-tx, timeouts
│   │   ├── s4-boundary-cascade.ts    # Ugly inputs, overflows, truncation, parent DELETE blast radius
│   │   ├── s5-wire-chaos.ts          # Optional TCP proxy: post-COMMIT RST, 40001/40P01, pool poison
│   │   └── s6-limit-ramp.ts          # Step-load ladder (10->50->100->250) finding latency/WAL/CPU knee
│   ├── analyze/
│   │   ├── fingerprint.ts            # SQL normalization & stable finding IDs
│   │   ├── shrinker.ts               # ddmin concurrency shrinker + 2/3 confirmation replay
│   │   └── explain-extract.ts        # Reduces 400-line EXPLAIN JSON to bottleneck nodes
│   ├── report/
│   │   ├── store.ts                  # Writes .dbcheck/runs/<sha>-<ts>.json + baseline updates
│   │   ├── diff.ts                   # Noise-aware regression comparison against dbcheck-baseline.json
│   │   └── packet.ts                 # ~300-token JSON + concise terminal summary generator
│   └── mcp/
│       └── server.ts                 # Optional MCP tool wrapper over core functions
├── demo-app/                         # Self-contained Express + Postgres app with 6 planted bugs
└── tests/                            # Vitest suite verifying each detector catches its planted bug
```

---

## 5. End-to-End Execution Flow (3-Command Contract)

```mermaid
flowchart TD
    A["dbcheck init"] --> B["Boot disposable PG 16 + run repo migrations"]
    B --> C["Read pg_catalog + routes/tests + compute schemaHash"]
    C --> D["Generate dbcheck.init.md + starter dbcheck.config.json"]
    D --> E["AI agent reads dbcheck.init.md once -> writes dbcheck.flows.json"]
    E --> F["dbcheck run"]
    F --> G["Validate spec + report uncovered tables/routes"]
    G --> H["Seed frozen templates: template_boundary & template_scale"]
    H --> I["Clone DB -> start target app w/ sqlcommenter hook + outbound guard"]
    I --> J["Run Suites S1..S6 (S5 optional)"]
    J --> K["Shrink races (ddmin) + confirm 2/3 + fingerprint dedup"]
    K --> L["Save .dbcheck/runs/*.json + diff vs dbcheck-baseline.json"]
    L --> M["Emit ~300-token ticket (or 1-line PASS)"]
    M --> N{"Findings > 0?"}
    N -- Yes --> O["AI edits 1-2 files -> dbcheck verify --id=<id>"]
    O --> M
    N -- No --> P["Done (optionally --save-baseline)"]
```

### CLI Commands

| Command | Behavior |
|---|---|
| `dbcheck init [--repo .]` | Auto-detects repo stack, runs migrations on disposable Postgres, inspects `pg_catalog`, scans routes/OpenAPI, writes `dbcheck.config.json` and `dbcheck.init.md`. |
| `dbcheck run [--suites s1,s2,s3,s4,s6] [--scale 100000] [--json] [--save-baseline]` | Runs validation, seeding, requested suites, shrinking, baseline diff, and cleanup. Exits `0` clean, `1` bug/regression found, `2` config/infra error. |
| `dbcheck verify --id <finding_id>` | Rebuilds only the template needed for that single finding, re-runs its minimal shrunk trigger, compares before/after metrics, and prints a ~50-token `PASS`/`FAIL`. |
| `dbcheck diff [--base dbcheck-baseline.json] [--head <run.json>]` | Compares two archived run files offline with zero database boot. |
| `dbcheck clean` | Force-terminates orphaned `dbcheck` containers and removes `dbcheck_tmp_*` databases. |

---

## 6. How `dbcheck` Runs Target Repos, Files & Processes

This is the single most common place prototype devtools break in real life. Treat target execution like a strict process supervisor.

### 6.1 Auto-Detection Matrix (`src/config/detect.ts`)

| Artifact Found | Detected | Inferred Command |
|---|---|---|
| `pnpm-lock.yaml` / `yarn.lock` / `bun.lockb` / `package-lock.json` | Package manager | `pnpm` / `yarn` / `bun` / `npm` |
| `prisma/schema.prisma` + `prisma/migrations/` | Prisma | `npx prisma migrate deploy` |
| `drizzle.config.*` + `drizzle/` | Drizzle | `npx drizzle-kit migrate` |
| `migrations/*.sql` or `db/migrations/*.sql` | Raw SQL | Apply sorted `.sql` files in `BEGIN; ... COMMIT;` via `pg` |
| `knexfile.*` | Knex | `npx knex migrate:latest` |
| `openapi.yaml` / `openapi.json` / `swagger.json` | OpenAPI spec | Parse routes + schemas directly |
| `package.json` `scripts.start` / `scripts.dev` | App server | Inferred `startCommand` (prefer production/built `start` over file-watching `dev`) |

When detection is ambiguous, `dbcheck init` writes its best guess into `dbcheck.config.json` with a `TODO_VERIFY` comment so the user or AI fixes one line instead of guessing silently.

### 6.2 Disposable Template Database Lifecycle (`src/runtime/template-db.ts`)

Never re-run migrations or re-insert 100k rows between tests. Build **three frozen templates once per run**:

1. `dbcheck_tpl_empty`: migrations applied, 0 rows.
2. `dbcheck_tpl_boundary`: migrations applied, ~50 to 200 adversarial boundary rows.
3. `dbcheck_tpl_scale`: migrations applied, `N` (default 50k to 100k) Zipf-skewed rows + `ANALYZE` executed.

Freeze each template (`UPDATE pg_database SET datistemplate = true, datallowconn = false WHERE datname = $1` or keep 0 active connections). Cloning a fresh test DB then runs:

```sql
-- Kill any lingering connections before cloning or dropping
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE datname = $1 AND pid <> pg_backend_pid();

CREATE DATABASE dbcheck_tmp_s1_run04 WITH TEMPLATE dbcheck_tpl_scale;
```

Resetting a 100k-row database takes **~100 to 300 ms** on local disk. Read-only sub-tests (like `EXPLAIN ANALYZE` or non-mutating boundary queries) reuse the same clone without recreating it.

### 6.3 Spawning & Supervising the Target App (`src/runtime/app-runner.ts`)

1. **Allocate a free loopback port** (`net.createServer().listen(0, '127.0.0.1')`).
2. **Build isolated environment variables** (never leak the user's real `.env` production secrets):
   - Override `DATABASE_URL`, `POSTGRES_URL`, `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` to point at `dbcheck_tmp_<run>`.
   - Override `PORT` to the allocated port and `NODE_ENV=test`.
   - Inject `NODE_OPTIONS=--import=<abs>/pg-comment-hook.mjs` for automatic SQL-to-source attribution.
   - Inject `HTTP_PROXY` / mock base URLs (e.g., `STRIPE_API_BASE=http://127.0.0.1:<mockPort>`) from `outbound-guard.ts`.
3. **Readiness probe:** Poll `GET <healthPath>` (default `/health`, fallback TCP connect check) every 100 ms up to `startupTimeoutMs` (default 15,000 ms).
4. **Log ring buffer:** Keep the last 200 lines of target `stdout`/`stderr` in memory. Attach only the last 15 relevant lines when a crash/500 occurs.
5. **Restart discipline:** Before cloning a fresh DB for a mutating suite, either swap the DB behind a clean app restart (default: safe against stale prepared statements and connection pools) or run one fresh app process per cloned DB.
6. **Guaranteed teardown:** Register `finally` blocks plus `SIGINT`/`SIGTERM` handlers. On Windows, kill the entire child tree (`taskkill /PID <pid> /T /F`) so `npm`/`tsx` wrappers never leave orphan Node servers holding ports or Postgres locks.

### 6.4 Zero-Edit SQL-to-Source Attribution (`src/runtime/hooks/pg-comment-hook.mjs`)

Postgres logs tell you *which SQL* ran, not *which file and line* in your repo issued it. Inject a tiny Node preload hook (loaded via `--import`) that wraps `pg.Client.prototype.query` and `pg.Pool.prototype.query` above TLS (zero cert issues, zero app code edits):

```js
// Simplified core of pg-comment-hook.mjs (runs inside target Node app)
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const pg = require('pg');

const ROOT = process.env.DBCHECK_REPO_ROOT ?? process.cwd();
const origQuery = pg.Client.prototype.query;

function findCallerFrame() {
  const err = new Error();
  const lines = (err.stack ?? '').split('\n').slice(2);
  for (const line of lines) {
    if (line.includes('node_modules') || line.includes('pg-comment-hook')) continue;
    const match = line.match(/\(?((?:[A-Za-z]:)?[^():]+):(\d+):\d+\)?/);
    if (match && match[1].includes(ROOT)) {
      const rel = match[1].replace(ROOT, '').replace(/^[\\/]+/, '').replace(/\\/g, '/');
      return `${rel}:${match[2]}`;
    }
  }
  return null;
}

pg.Client.prototype.query = function patchedQuery(config, ...rest) {
  const caller = findCallerFrame();
  if (caller && typeof config === 'string' && !config.includes('/*dbcheck:')) {
    config = `/*dbcheck:${caller}*/ ${config}`;
  } else if (caller && config && typeof config.text === 'string' && !config.text.includes('/*dbcheck:')) {
    config = { ...config, text: `/*dbcheck:${caller}*/ ${config.text}` };
  }
  return origQuery.call(this, config, ...rest);
};
```

> **Caveat:** ESM-bundled drivers (`postgres.js`, Prisma's Rust query engine) bypass `require('pg')`. Handle Prisma via its `$on('query')` hook or optional log mode, and fall back to matching normalized SQL tokens against repo AST string literals when caller comments are absent.

### 6.5 Async Workers & External HTTP Isolation

- **External HTTP (`outbound-guard.ts`):** Runs a tiny local stub HTTP server returning `200 {}` (or configured stub responses per host/path) and logs any unexpected outbound attempt so real Stripe charges, emails, or webhooks never fire.
- **Background jobs / queues:** Allow any flow step in `dbcheck.flows.json` to specify `waitForSql` (poll a SQL condition every 50 ms up to `timeoutMs`, e.g., `SELECT status FROM jobs WHERE id = $1 -> 'done'`).

---

## 7. Config, Flow Spec & Generated AI Briefing Formats

### 7.1 `dbcheck.config.json` (Generated by `init`, Checked Into Repo)

```json
{
  "$schema": "./node_modules/dbcheck/schema/config.schema.json",
  "engine": "postgres",
  "postgres": {
    "mode": "docker",
    "image": "postgres:16-alpine",
    "extensions": ["pg_stat_statements", "pgcrypto"]
  },
  "migrations": {
    "command": "npx prisma migrate deploy",
    "timeoutMs": 30000
  },
  "app": {
    "startCommand": "node dist/server.js",
    "healthPath": "/health",
    "startupTimeoutMs": 15000,
    "env": {
      "JWT_SECRET": "dbcheck-local-secret",
      "STRIPE_API_BASE": "${DBCHECK_MOCK_HTTP}/stripe"
    }
  },
  "seed": {
    "scaleRowsPerRootTable": 25000,
    "zipfSkew": 1.2,
    "prngSeed": 42,
    "customSeedCommand": null
  },
  "thresholds": {
    "nPlusOneSlope": 0.5,
    "seqScanMinRows": 5000,
    "rowsRemovedRatio": 0.85,
    "idleInTxMaxMs": 1000,
    "lockWaitMaxMs": 500,
    "p95RegressionPct": 30,
    "p95MinAbsDeltaMs": 15
  }
}
```

### 7.2 `dbcheck.flows.json` (Written Once by the AI Agent)

```json
{
  "schemaHash": "sha256:9f82c1d4...",
  "flows": [
    {
      "id": "wallet_checkout",
      "description": "User signs up, funds wallet, places order, optionally refunds.",
      "tags": ["mutating", "money", "concurrency-target"],
      "steps": [
        {
          "id": "signup",
          "method": "POST",
          "path": "/api/auth/signup",
          "body": { "email": "u_${rand}@test.local", "password": "Password123!" },
          "expectStatus": [200, 201],
          "extract": { "token": "$.token", "userId": "$.user.id" }
        },
        {
          "id": "fund",
          "method": "POST",
          "path": "/api/wallets/${userId}/deposit",
          "headers": { "Authorization": "Bearer ${token}" },
          "body": { "amount": 1000 },
          "expectStatus": [200]
        },
        {
          "id": "withdraw",
          "method": "POST",
          "path": "/api/wallets/${userId}/withdraw",
          "headers": { "Authorization": "Bearer ${token}" },
          "body": { "amount": 100 },
          "expectStatus": [200, 409],
          "attack": {
            "mode": "same_key_burst",
            "concurrency": 20,
            "boundaryFields": ["amount"]
          }
        }
      ],
      "invariants": [
        {
          "id": "no_negative_balance",
          "sql": "SELECT COUNT(*) FROM wallets WHERE user_id = $1 AND balance < 0",
          "params": ["${userId}"],
          "expect": 0
        },
        {
          "id": "exact_ledger_conservation",
          "sql": "SELECT (SELECT balance FROM wallets WHERE user_id = $1) + COALESCE((SELECT SUM(amount) FROM orders WHERE user_id = $1 AND status = 'paid'), 0) - 1000",
          "params": ["${userId}"],
          "expect": 0
        }
      ]
    },
    {
      "id": "list_orders",
      "description": "Paginated order list for N+1 and index scan detection.",
      "tags": ["read", "scale-target"],
      "steps": [
        {
          "id": "list_small",
          "method": "GET",
          "path": "/api/orders?limit=5",
          "headers": { "Authorization": "Bearer ${seed.authToken}" },
          "expectStatus": [200],
          "attack": { "mode": "dual_limit", "smallLimit": 5, "largeLimit": 50 }
        }
      ],
      "invariants": []
    }
  ]
}
```

### 7.3 `dbcheck.init.md` (Generated Briefing Given to the AI Agent)

`dbcheck init` outputs a short Markdown file (typically < 150 lines) containing exact facts pulled straight from Postgres and the router:

1. **Schema hash** (so later runs detect drift).
2. **Every table**, columns, types, `NOT NULL`, `UNIQUE`, `FK -> target`, `CHECK`, and existing indexes.
3. **Every discovered HTTP route** (method, path, source file/line).
4. **Checklist prompt** asking the AI to:
   - cover every table and route in `dbcheck.flows.json` (or mark why it is intentionally excluded),
   - specify domain invariants for numeric/money/inventory/status columns,
   - tag any step that triggers external HTTP calls or async queue jobs,
   - avoid guessing endpoints that are not in the list.

When schema drift happens later, `dbcheck run` prints only the delta (added/dropped columns or routes returning 404) so the AI patches the one broken flow instead of rereading the entire repo.

---

## 8. Live Schema Introspection & Coverage Audit

### Key `pg_catalog` Queries (`src/introspect/pg-catalog.ts`)

1. **Tables & columns:** `information_schema.columns` joined with `pg_attribute` / `pg_class` for accurate Postgres types (`udt_name`, `character_maximum_length`, `numeric_precision`, `numeric_scale`, `is_identity`, `column_default`).
2. **Constraints (PK, FK, UNIQUE, CHECK):** `pg_constraint` with `pg_get_constraintdef(oid)`, capturing `confdeltype` (`a`=no action, `c`=cascade, `n`=set null, `d`=set default) for the cascade blast-radius suite.
3. **Indexes (including partial & `NULLS NOT DISTINCT`):** `pg_index` + `pg_get_indexdef(indexrelid)` to detect which columns are indexed and whether uniqueness rules apply conditionally.
4. **Estimated row counts & triggers:** `pg_stat_user_tables` and `pg_trigger WHERE NOT tgisinternal`.

### Schema Hash & Coverage Audit (`src/introspect/coverage.ts`)

- Sort tables, columns, constraints, and indexes deterministically and compute `sha256` -> `schemaHash`.
- After `dbcheck run` finishes, intersect the tables actually touched (via `pg_stat_user_tables` `seq_scan + idx_scan + n_tup_ins + n_tup_upd + n_tup_del` delta) and the routes called against the full catalog.
- Print explicit coverage metrics:
  ```text
  Coverage: 8/10 tables exercised (untested: audit_logs, webhook_events)
            11/14 routes exercised (untested: DELETE /admin/users/:id, POST /webhooks/stripe, GET /metrics)
  ```

---

## 9. Synthetic Data Engine (Boundary DB + Skewed Scale DB)

### 9.1 Foreign-Key Ordering & Cyclic FKs (`src/seed/topo.ts`)

1. Build directed graph `parent -> child` from `pg_constraint` (`contype = 'f'`).
2. Ignore self-references (`parent == child`) during initial ordering; populate self-FK columns as `NULL` (or point to an earlier batch) in pass 2.
3. Run Kahn's topological sort. If a cycle remains (e.g., `users.primary_org_id -> orgs.id` and `orgs.owner_id -> users.id`), break the cycle at a **nullable** FK column, insert rows with `NULL` in pass 1, and `UPDATE` them to real parent IDs in pass 2.
4. If a **NOT NULL** cycle exists (rare), emit a clear warning and defer to `seed.customSeedCommand` or `DEFERRABLE INITIALLY DEFERRED` inserts inside one transaction.

### 9.2 Boundary DB Generator (~50 to 200 Rows)

| PostgreSQL Type | Adversarial Values Generated |
|---|---|
| `TEXT` / `VARCHAR(n)` | `""`, `"   "`, single char, exact length `n`, `n+1` (truncation test), 4-byte emoji `"😀🔥"`, RTL/combining Unicode, SQL/HTML metacharacters (`' OR 1=1 --`, `<b>x</b>`), case variants (`"Alice@X.com"` vs `"alice@x.com"`). |
| `INT4` / `INT8` | `0`, `-1`, `1`, `MAX`, `MIN` (respecting `CHECK`). |
| `NUMERIC(p, s)` | `0.00`, `0.01`, `-0.01`, rounding edges (`0.005`, `19.995`), max representable value. |
| `TIMESTAMPTZ` | Epoch `1970-01-01T00:00:00Z`, DST spring-forward/fall-back timestamps, leap day `2024-02-29`, year `2099`, microsecond ties. |
| `JSONB` | `{}`, `[]`, `null`, deeply nested object (depth 8), keys containing dots/quotes. |
| `BOOLEAN` / `ENUM` | Every enum label plus `NULL` when nullable. |
| `ON DELETE CASCADE` | At least 1 parent with 25+ grandchildren so cascade deletion tests measure real blast radius. |

### 9.3 Scale DB Generator (50k to 250k Rows with Zipf Skew)

Uniform random foreign keys hide bad query plans and hot-row lock contention. Real apps have heavy skew (power users, hot products, popular tenants):

- **Zipf sampling:** Assign parent ID `i` (1-indexed) weight `w(i) = 1 / i^s` (default `s = 1.2`). With 10,000 users and 100,000 orders, the top ~1% of users own a huge share of rows, matching production hotspots.
- **High-speed bulk load:** Stream CSV/TSV rows through `pg-copy-streams` (`COPY table (cols) FROM STDIN WITH (FORMAT csv)`) instead of row-by-row `INSERT`s. Loading 100k rows takes **< 2 seconds** locally.
- **Stats refresh:** Run `VACUUM ANALYZE;` immediately after loading so Postgres builds accurate histograms and MCV (most common values) statistics before `EXPLAIN ANALYZE` runs.
- **`CHECK` constraint handling:** Parse simple bounds (`x >= 0`, `x > 0`, `status IN (...)`, `end_at > start_at`) into generator domains. Complex `CHECK` expressions fail fast with a warning rather than looping infinitely on rejections.

---

## 10. The 6 Fault-Finding & Stress Suites

### Suite 1: Concurrency, Race & Deadlock Bombardment (`s1-concurrency.ts`)

- **Mechanism:** Clones `template_scale` (or `template_boundary`), runs flow setup steps once to create target rows (e.g., wallet with `balance = 1000`), then spawns `concurrency` (default 20) parallel HTTP requests held behind a **user-space barrier** (`Promise.all` starting after TCP sockets are pre-warmed) so all 20 hit the server within milliseconds.
- **Opposite-order deadlock test:** If two mutating steps touch overlapping resources `(A, B)`, fire `call(A, B)` and `call(B, A)` simultaneously across 10 trials with random 0 to 15 ms jitter.
- **Checks:**
  - Any HTTP `5xx` or unhandled `40P01` (deadlock detected) / `40001` (serialization failure).
  - Duplicate rows violating expected uniqueness.
  - Every flow `invariant` SQL query (e.g., `balance < 0`, ledger sum != 1000).
- **Re-verification:** Because timing varies, re-run any detected race up to 3 times; flag as `CONFIRMED` only if it reproduces >= 2/3 times (else `FLAKY_RACE`).

### Suite 2: Scale Cliffs, `EXPLAIN (ANALYZE, BUFFERS)` & N+1 Detector (`s2-scale-explain.ts`)

- **Dual-limit N+1 detection:** Execute read endpoints twice on `template_scale` with small vs large limits (e.g., `limit=5` vs `limit=50`), counting SQL queries executed inside Postgres (`pg_stat_statements` `calls` delta, or query hook counter). Compute slope:
  $$\text{slope} = \frac{Q_{50} - Q_{5}}{50 - 5}$$
  If `slope >= 0.5` (meaning ~1+ extra query per returned row), flag `n_plus_one` and print the hottest normalized query.
- **Plan-tree analysis:** Take the top slow/frequent queries captured during the run (excluding `INSERT`/`UPDATE` setup) and execute `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` using real parameter values. Flag:
  - `Seq Scan` on tables with `>= seqScanMinRows` (5,000 rows).
  - High filter waste: `Rows Removed by Filter / (Actual Rows + Rows Removed by Filter) >= 0.85`.
  - Disk spills: `Temp Read Blocks > 0` or `Temp Written Blocks > 0`.
  - Buffer pressure: extreme `Shared Read Blocks + Shared Hit Blocks` per returned row.
  - Unbounded responses: `SELECT` returning > 1,000 rows or > 2 MB payload without `LIMIT`.

### Suite 3: Connection Pool, Lock-Queue & Timeout Torture (`s3-pool-locks.ts`)

- **Background sampler:** Open one dedicated observer connection (outside the app's pool) polling every **50 ms** during stress bursts:
  ```sql
  SELECT pid, state, wait_event_type, wait_event,
         EXTRACT(EPOCH FROM (now() - xact_start)) * 1000 AS xact_ms,
         EXTRACT(EPOCH FROM (now() - state_change)) * 1000 AS state_ms,
         pg_blocking_pids(pid) AS blockers,
         LEFT(query, 240) AS query
  FROM pg_stat_activity
  WHERE datname = $1 AND pid <> pg_backend_pid();
  ```
- **Checks:**
  - `idle in transaction` sessions persisting `> idleInTxMaxMs` (1,000 ms), the classic leaked transaction on an error path.
  - Lock wait chains (`array_length(blockers, 1) > 0`) lasting `> lockWaitMaxMs` (500 ms).
  - Active queries exceeding `statement_timeout` (flags missing timeouts).
  - Pool starvation: client request wait times spiking while Postgres CPU stays idle.

### Suite 4: Boundary, Encoding, Precision & Cascade Destruction (`s4-boundary-cascade.ts`)

- **Input mutation pass:** Clone each valid flow step and swap one field listed in `boundaryFields` (or inferred from column types) with adversarial values (negative amount, `0`, `MAX_INT`, `0.005`, empty string, `n+1` length, emoji, `NULL`).
- **Checks:**
  - Unhandled `500` errors (expected `400`/`422` validation rejects are passes).
  - Silent truncation (inserted string length < sent string length).
  - Precision loss (`NUMERIC` rounding mismatch).
  - **Cascade blast radius:** On `DELETE` endpoints targeting parent tables with `ON DELETE CASCADE`, measure total deleted rows across *all* child tables using `pg_stat_user_tables.n_tup_del` delta; flag unexpectedly huge wipes (e.g., deleting 1 test row wiped > 100 child rows).

### Suite 5: Chaos & Wire-Fault Stress (Optional, `s5-wire-chaos.ts`)

Toggleable module inspired by `wirefault`. Inserts a transparent loopback TCP proxy between the target app and Postgres 16 to test network recovery:
- Injects synthetic `40001` / `40P01` / `57P03` errors mid-transaction.
- Drops the TCP connection (`RST`) right after `ReadyForQuery` transitions `T -> I` (commit succeeded server-side, client never received the ack).
- Drops idle pooled connections between bursts.
- Verifies all flow invariants still hold after the client's retry window (capped at 3s during sweeps; confirmed once with unmodified timing).

### Suite 6: Database-Limit Stress Ramp (`s6-limit-ramp.ts`)

Built specifically to push the app + PostgreSQL setup to its breaking point and find the exact **capacity knee**:

- Steps concurrency upward in stages (default: `10 → 25 → 50 → 100 → 200 → 300` concurrent workers, 10 seconds per stage) using a realistic mix of read + write flows on `template_scale`.
- Re-enables `synchronous_commit=on` for honest write durability latency.
- Records per stage: throughput (`req/s`), error rate (`%`), `p50`/`p95`/`p99` ms, active PG connections, lock-wait count, temp bytes written, and container RAM/CPU (`docker stats --no-stream`).
- **Auto-stop breaker:** Stops ramping when error rate > 5% or `p95` > 5,000 ms for 3 consecutive seconds so the host laptop stays responsive.
- Reports the exact **safe ceiling** (highest concurrency with < 1% errors and p95 < 250 ms) and the **first resource bottleneck** observed (e.g., "maxed `max_connections` at 150", "lock contention spiked on `wallets` row #1", or "temp disk spills started at concurrency 100").

---

## 11. Repro Shrinking, Fingerprinting & Noise Control

### Query Fingerprinting (`src/analyze/fingerprint.ts`)

1. Strip `/*dbcheck:file:line*/` comment (storing `file:line` separately as metadata).
2. Replace string/numeric literals with `$?`, collapse whitespace, lowercase SQL keywords, collapse `IN ($?, $?, ...)` to `IN (...)`.
3. Hash `findingClass + normalizedSql + sourceLocation` (SHA-1 truncated to 8 hex chars) for stable IDs across commits (e.g., `n_plus_one_3f91a2c0`).

### Delta-Debugging (`ddmin`) Concurrency Shrinker (`src/analyze/shrinker.ts`)

When a 20-request burst breaks `no_negative_balance`:
1. Confirm the 20-request burst reproduces cleanly.
2. Binary-search concurrency downward (`20 → 10 → 5 → 3 → 2`).
3. At each candidate size `m`, run up to 3 trials on a fresh template clone.
4. Keep the smallest `m` that still violates the invariant. Most lost-update races shrink all the way down to **2 colliding requests**.

### `EXPLAIN JSON` Bottleneck Extractor (`src/analyze/explain-extract.ts`)

Walk the JSON plan tree recursively and output only the top 1 to 2 offending nodes (never dump all 400 lines):
- `nodeType` (`Seq Scan`), `relationName` (`orders`), `actualRows`, `rowsRemovedByFilter`, `sharedHitBlocks`, `sharedReadBlocks`, `tempWrittenBlocks`, `actualTotalTimeMs`, and `filter`/`indexCond`.

---

## 12. Timing Archives, Baselines & Regression Diffing

### Full Run Archive (`.dbcheck/runs/<git-sha>-<timestamp>.json`)

Saved on **every** run (including clean passes) so zero work goes to waste:

```json
{
  "runId": "a1b2c3d-20261224T180500Z",
  "gitSha": "a1b2c3d",
  "schemaHash": "sha256:9f82c1d4...",
  "pgVersion": "16.4",
  "scaleRows": 25000,
  "durationMs": 28400,
  "coverage": { "tablesHit": 8, "tablesTotal": 10, "routesHit": 11, "routesTotal": 14 },
  "summary": { "bugs": 2, "flaky": 0, "regressions": 1 },
  "metrics": {
    "GET /api/orders?limit=50": { "p50Ms": 310, "p95Ms": 410, "p99Ms": 480, "queries": 101, "sharedBlocks": 8420, "topPlanNode": "Index Scan" },
    "POST /api/wallets/:id/withdraw": { "p50Ms": 14, "p95Ms": 39, "p99Ms": 82, "queries": 3, "sharedBlocks": 18, "topPlanNode": "Index Scan" }
  },
  "limitRamp": [
    { "concurrency": 10, "rps": 312, "errPct": 0.0, "p95Ms": 34, "peakConns": 11, "lockWaits": 0, "tempMB": 0 },
    { "concurrency": 50, "rps": 490, "errPct": 0.4, "p95Ms": 148, "peakConns": 22, "lockWaits": 9, "tempMB": 0 },
    { "concurrency": 100, "rps": 468, "errPct": 6.2, "p95Ms": 890, "peakConns": 48, "lockWaits": 64, "tempMB": 12.4 }
  ],
  "findings": [ /* full finding details + minimal repros */ ]
}
```

### Noise-Aware Regression Diffing Rules (`src/report/diff.ts`)

Flag a regression vs `dbcheck-baseline.json` **only** when one of these crosses a meaningful threshold:
- **Hard structural regression:** `queries` count increased by `>= 2` and `>= 25%` (catches N+1 regressions immediately with zero timing noise!).
- **Plan regression:** `Index Scan` / `Index Only Scan` changed to `Seq Scan` on a table with `>= seqScanMinRows`.
- **Latency regression:** `p95Ms` increased by **both** `>= 30%` **and** `>= 15 ms` (prevents noisy alerts like `2 ms -> 3 ms`).
- **Buffer/disk regression:** `sharedBlocks` doubled, or `tempWrittenBlocks` went from `0` to `> 0`.
- **Capacity knee regression:** safe max concurrency dropped by `>= 25%`.

### Compact AI Packet (~250 to 350 Tokens)

```json
{
  "status": "FAIL",
  "bugs": [
    {
      "id": "lost_update_7a21c0",
      "suite": "s1_concurrency",
      "source": "src/wallets/repo.ts:34",
      "trigger": "2 concurrent POST /api/wallets/:id/withdraw {amount:100} on balance=1000",
      "invariant": "exact_ledger_conservation (delta=-100)",
      "evidence": "2/2 returned 200; SELECT balance has no FOR UPDATE / atomic guard",
      "repro_confirm": "3/3",
      "verify": "dbcheck verify --id lost_update_7a21c0"
    },
    {
      "id": "n_plus_one_3f91a2",
      "suite": "s2_scale_explain",
      "source": "src/orders/repo.ts:47",
      "trigger": "GET /api/orders?limit=50 (25k orders, Zipf 1.2)",
      "evidence": "limit=5 -> 11q; limit=50 -> 101q (slope 2.0); p95=410ms; hot_sql='SELECT * FROM order_items WHERE order_id=$1'",
      "verify": "dbcheck verify --id n_plus_one_3f91a2"
    }
  ],
  "full_log": ".dbcheck/runs/a1b2c3d-20261224T180500Z.json"
}
```

When everything passes with zero regressions, stdout to the AI is literally **one line**:  
`PASS: 0 bugs, 0 regressions, 8/10 tables, 11/14 routes, safe ceiling=50 conc (490 rps). Log: .dbcheck/runs/...json`

---

## 13. AI Agent Integration & Token-Economics Benchmark

### Optional MCP Tools (`src/mcp/server.ts`)

Expose four thin tools over the CLI core (only after the CLI works reliably):
- `dbcheck_init()` -> returns path to `dbcheck.init.md` and `dbcheck.config.json`.
- `dbcheck_run(suites?)` -> returns compact JSON packet (never the full archive).
- `dbcheck_verify(findingId)` -> returns single-finding `PASS`/`FAIL` + before/after delta.
- `dbcheck_diff(base?, head?)` -> returns only regressions crossing thresholds.

### Matched Evaluation Protocol (Proving It Actually Saves Tokens)

Compare two arms on the **same** set of 6 to 10 planted/real Postgres backend bugs (same model, same repo snapshot, fresh session per task):

- **Arm A (Baseline):** Plain coding agent + strong `SKILL.md` instructing it to inspect Postgres queries, check `EXPLAIN ANALYZE`, test concurrency, and fix bugs.
- **Arm B (`dbcheck`):** Same coding agent running `dbcheck run` / `dbcheck verify` with `dbcheck.flows.json`.

**Measure on every arm (include ALL setup/retries/cache reads):**
1. Verified bug-fix rate (does a hidden independent check confirm the bug is actually fixed without breaking normal behavior?).
2. Fresh input tokens, cached input tokens, cache write tokens (if applicable), and output tokens.
3. Total wall-clock time (local compute + model wait time reported separately).
4. False-positive rate on clean endpoints (must stay `<= 10%`).

**Kill / pivot gates:**
- If `dbcheck` misses >= 30% of planted bugs, fix the detectors before adding UI or MCP features.
- If Arm B fails to reduce median turns or total cost on concurrency/N+1/scale bugs vs Arm A, inspect whether the packet was too verbose or the setup cost wiped out savings.

---

## 14. Safety Fences, Outbound Isolation & Windows Gotchas

### Hard Database Safety Fences (`src/runtime/safety.ts`)

Refuse to run (exit `2`) unless **all** of the following hold:
1. Host is strictly `127.0.0.1`, `localhost`, or `::1` (or explicit `--allow-remote-disposable` flag).
2. Database names created/dropped start with `dbcheck_tmp_` or `dbcheck_tpl_`.
3. Never run `DROP DATABASE` on `postgres`, `template0`, `template1`, or any DB missing a `public._dbcheck_marker` table created by `dbcheck` itself.

### Outbound Side-Effect Prevention

- Start a local stub HTTP server (`127.0.0.1:<mockPort>`) and remap any third-party base URLs configured in `dbcheck.config.json` (`STRIPE_API_BASE`, `SENDGRID_URL`, `WEBHOOK_URL`).
- Log attempted outbound hits in the run report so users know which external integrations ran during stress tests.

### Windows-Specific Engineering Details

- **Orphaned child processes:** Calling `child.kill()` on Windows only terminates `cmd.exe` or `npm.cmd`, leaving the real `node.exe` running on the port. Always kill via `taskkill /PID <pid> /T /F` inside `proc-kill.ts`.
- **Path normalization:** `pg-comment-hook.mjs` must normalize backslashes (`\`) to `/` and handle Windows drive letters (`C:\...`) when matching stack frames against `DBCHECK_REPO_ROOT`.
- **Ephemeral port exhaustion (`TIME_WAIT`):** Under Suite 6 (`200–300` concurrent requests), always reuse `undici` keep-alive `Agent` pools instead of opening a fresh TCP socket per request.
- **Docker Desktop RAM:** Keep `shared_buffers=256MB` and drop finished `dbcheck_tmp_*` databases immediately after each suite completes so VHDX disk size stays flat.
- **File locking:** Clean up `.dbcheck/runs/` temp files with atomic write-then-rename; ignore Defender lag on first Docker image pull.

---

## 15. 6-Week Build Roadmap & Planted-Bug Demo App

### Self-Contained Demo Target App (`demo-app/`)

Build a tiny realistic Express + `pg` + PostgreSQL 16 API (users, wallets, orders, order_items, promo_codes, jobs) with **6 deliberate bugs** so every suite has an automated pass/fail self-test from Week 1:

1. **Lost update (double-spend):** `POST /api/wallets/:id/withdraw` reads balance, checks `>= amount` in JS, then updates without `FOR UPDATE` or atomic `WHERE`.
2. **Deadlock (`40P01`):** `POST /api/wallets/transfer` locks `from_id` then `to_id` (transferring `A->B` and `B->A` simultaneously deadlocks).
3. **N+1 loop:** `GET /api/orders?limit=50` queries orders then loops in JS fetching `order_items` per order.
4. **Missing index (`Seq Scan`):** `GET /api/orders?status=pending&userId=...` filters unindexed columns on 50k skewed rows.
5. **Leaked transaction (`idle in transaction`):** `POST /api/orders` starts `BEGIN`, throws on invalid promo code, forgets `ROLLBACK` before returning `client` to pool.
6. **Boundary / cascade bug:** `POST /api/orders` crashes with `500` on negative/overflow quantity, and `DELETE /api/users/:id` silently cascades and wipes 30+ historical order rows.

### Build Schedule

| Week | Deliverable | Done Check |
|---|---|---|
| **Week 1** | `docker-pg.ts`, `safety.ts`, `template-db.ts`, `pg-catalog.ts`, `topo.ts`, `scale-gen.ts` (`COPY` loader), `app-runner.ts` + `proc-kill.ts` | Boots PG 16, migrates `demo-app`, seeds 50k Zipf rows in < 3s, clones template in < 300 ms, starts/stops cleanly on Windows. |
| **Week 2 (MVP)** | `pg-comment-hook.mjs`, `flow-executor.ts`, `s1-concurrency.ts`, `s2-scale-explain.ts`, `shrinker.ts`, `packet.ts`, `init-brief.ts` | `dbcheck init` generates `dbcheck.init.md`; `dbcheck run` catches Bugs #1, #2, #3, and #4 automatically and shrinks Bug #1 to 2 colliding calls. |
| **Week 3** | `s3-pool-locks.ts`, `s4-boundary-cascade.ts`, `coverage.ts`, `outbound-guard.ts` | Catches Bugs #5 and #6 automatically; prints exact untested table/route gaps. |
| **Week 4** | `s6-limit-ramp.ts`, `store.ts`, `diff.ts`, `dbcheck verify --id=...` | Saves clean baseline; detects an injected N+1/index regression across two commits; verifies fixes in < 2s. |
| **Week 5** | Test on **2 real open-source Postgres repos** (Express/Fastify/Prisma or Drizzle); fix real-world seeding/detection quirks + optional `s5-wire-chaos.ts`. | Document real FP rate, setup friction, and any real/seeded bugs discovered. |
| **Week 6** | Optional MCP server + **matched token/time benchmark** (Arm A plain agent + `SKILL.md` vs Arm B `dbcheck`) + README with real charts and numbers. | Reproducible evaluation table showing exact tokens, time, and fix rate across all tasks. |

---

## 16. Interview Defense & Grounded Resume Template

### Hard Technical Questions You Will Be Ready to Answer

1. **"How do you seed 100k valid rows with cyclic foreign keys without slowing down every test?"**  
   Topological sort via Kahn's algorithm with nullable-FK cycle breaking (2-pass insert + backfill), Zipf skew (`1/i^s`) streamed via `COPY FROM STDIN`, `VACUUM ANALYZE`, frozen into a Postgres template DB cloned via `CREATE DATABASE ... TEMPLATE` in ~100 to 300 ms.
2. **"How do you catch races without flaky tests or false alarms?"**  
   Pre-warmed barrier-synchronized bursts, universal + invariant checks, `ddmin` shrinking down to minimal colliding requests (typically 2), and 2/3 reproduction confirmation.
3. **"How do you avoid overwhelming an AI agent with giant Postgres `EXPLAIN` output?"**  
   Query fingerprinting + plan-tree JSON extraction reducing 400 lines to the 1 to 2 bottleneck nodes (`Seq Scan`, `rowsRemovedRatio`, `sharedBlocks`, `tempBlocks`), paired with `sqlcommenter`-style Node preload caller attribution (`/*dbcheck:file:line*/`), delivering a ~300-token fix ticket.
4. **"How do you handle hidden business-logic ordering without fragile static guessing?"**  
   `dbcheck init` generates a schema-grounded briefing (`dbcheck.init.md`) from live `pg_catalog` and routes; the AI fills `dbcheck.flows.json` once; `dbcheck run` validates coverage against the live database and reuses the cached spec at 0 tokens on future commits.

### Resume Bullet Template (Fill `[X]/[Y]/[Z]` Only After Real Runs)

> Built **`dbcheck`**, a zero-config PostgreSQL stress, correctness, and regression verifier (TypeScript, Node.js, Docker, PG 16) featuring `pg_catalog` introspection, FK-safe Zipf-skewed `COPY` seeding, template-DB cloning, barrier-synchronized concurrency testing with `ddmin` shrinking, `EXPLAIN (ANALYZE, BUFFERS)` / N+1 detection, and per-commit baseline diffing; caught `[X]` bugs across `[Y]` repos and reduced AI debugging cost by `[Z]%` vs. a plain agent + `SKILL.md` baseline.
