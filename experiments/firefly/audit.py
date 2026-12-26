"""Independent HTTP + SQL audit for Firefly III v6.7.24 against PostgreSQL 16."""
from __future__ import annotations

import concurrent.futures
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import uuid

import httpx
import psycopg

from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db
from target import APP_CONTAINER, cleanup_container

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-firefly"
TARGET = HERE / "target.py"
DB_NAME = "dbcheck_tmp_firefly_audit"


def _auth_headers() -> dict[str, str]:
    flows = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf8"))["flows"]
    return dict(flows[0]["steps"][0]["headers"])


def _seed_temp_db(pg, dbname: str) -> None:
    env = os.environ.copy()
    dsn = build_dsn(pg, dbname)
    env.update(
        DATABASE_URL=dsn,
        PGHOST=pg.host,
        PGPORT=str(pg.port),
        PGDATABASE=dbname,
        PGUSER=pg.user,
        PGPASSWORD=pg.password,
        DBCHECK_SCALE_ROWS="2000",
    )
    subprocess.run([sys.executable, str(TARGET), "migrate"], env=env, check=True)
    subprocess.run([sys.executable, str(TARGET), "seed"], env=env, check=True)


def _trace_get(client: httpx.Client, observer: psycopg.Connection, container: str, path: str):
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.get(path)
    if resp.status_code >= 400:
        raise RuntimeError(f"GET {path} -> HTTP {resp.status_code}: {resp.text[:400]}")
    data = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")
    raw = subprocess.run(
        ["docker", "logs", "--tail", "3000", container],
        check=True,
        capture_output=True,
        encoding="utf8",
        errors="replace",
    )
    combined = raw.stdout + "\n" + raw.stderr
    assert token + "start" in combined and token + "end" in combined
    segment = combined.split(token + "start")[-1].split(token + "end")[0]
    sql = re.findall(
        r"LOG:  (?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
        segment,
        re.I,
    )
    temp_files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    return data, sql, temp_files


def _sql_balances(db: psycopg.Connection) -> tuple[Decimal, Decimal, Decimal, int]:
    b1 = db.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE account_id=1 AND deleted_at IS NULL"
    ).fetchone()[0]
    b2 = db.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE account_id=2 AND deleted_at IS NULL"
    ).fetchone()[0]
    total = db.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE deleted_at IS NULL"
    ).fetchone()[0]
    journals = db.execute(
        "SELECT count(*) FROM transaction_journals WHERE deleted_at IS NULL"
    ).fetchone()[0]
    return Decimal(str(b1)), Decimal(str(b2)), Decimal(str(total)), int(journals)


def _http_balance(client: httpx.Client, acct_id: int) -> Decimal:
    r = client.get(f"/api/v1/accounts/{acct_id}")
    if r.status_code >= 400:
        raise RuntimeError(f"GET /api/v1/accounts/{acct_id} -> HTTP {r.status_code}: {r.text[:400]}")
    val = r.json()["data"]["attributes"]["current_balance"]
    return Decimal(str(val))


def _post_transfer(
    base_url: str,
    headers: dict[str, str],
    src: int,
    dst: int,
    amount: str,
    desc: str,
    err_dup: bool = False,
    barrier: threading.Barrier | None = None,
) -> tuple[int, str]:
    payload = {
        "error_if_duplicate_hash": err_dup,
        "apply_rules": False,
        "fire_webhooks": False,
        "transactions": [
            {
                "type": "transfer",
                "date": "2026-06-15T12:00:00+00:00",
                "amount": amount,
                "description": desc,
                "currency_code": "USD",
                "source_id": str(src),
                "destination_id": str(dst),
            }
        ],
    }
    with httpx.Client(base_url=base_url, headers=headers, timeout=120, trust_env=False) as c:
        if barrier is not None:
            barrier.wait(timeout=60)
        r = c.post("/api/v1/transactions", json=payload)
        return r.status_code, r.text[:240]


def audit(
    base_url: str,
    headers: dict[str, str],
    db: psycopg.Connection,
    observer: psycopg.Connection,
    container: str,
) -> dict:
    out: dict = {}
    with httpx.Client(base_url=base_url, headers=headers, timeout=120, trust_env=False) as client:
        # 1. Statement counts & temp files.
        client.get("/api/v1/transactions?type=transfer&limit=5&page=1").raise_for_status()
        client.get("/api/v1/accounts?type=asset&limit=5&page=1").raise_for_status()
        for name, path in (
            ("tx_transfer_5", "/api/v1/transactions?type=transfer&limit=5&page=1"),
            ("tx_transfer_50", "/api/v1/transactions?type=transfer&limit=50&page=1"),
            ("accounts_5", "/api/v1/accounts?type=asset&limit=5&page=1"),
            ("accounts_50", "/api/v1/accounts?type=asset&limit=50&page=1"),
        ):
            data, sql, temp_files = _trace_get(client, observer, container, path)
            out[name] = {
                "statements": len(sql),
                "tempFileBytes": temp_files,
                "returnedItems": len(data.get("data", [])),
            }

        observer.execute(f"ALTER DATABASE {DB_NAME} RESET log_statement")
        # 2. Pagination check (pages 1..4, limit=50).
        seen_ids = []
        for page in range(1, 5):
            r = client.get(f"/api/v1/transactions?type=transfer&limit=50&page={page}")
            r.raise_for_status()
            seen_ids.extend(int(item["id"]) for item in r.json()["data"])
        out["pagination_page1_4"] = {
            "returned": len(seen_ids),
            "distinct": len(set(seen_ids)),
            "noOverlap": len(seen_ids) == len(set(seen_ids)),
        }

        # 3. Single-transfer control (25.00 USD from Checking 1 to Savings 2).
        b1_0, b2_0, tot_0, j_0 = _sql_balances(db)
        hb1_0, hb2_0 = _http_balance(client, 1), _http_balance(client, 2)
        sc, body = _post_transfer(base_url, headers, 1, 2, "25.00", "Control transfer 1")
        b1_1, b2_1, tot_1, j_1 = _sql_balances(db)
        hb1_1, hb2_1 = _http_balance(client, 1), _http_balance(client, 2)
        out["single_transfer_control"] = {
            "status": sc,
            "errorSample": None if sc == 200 else body,
            "initialSql": {"checking": str(b1_0), "savings": str(b2_0), "globalSum": str(tot_0)},
            "initialHttp": {"checking": str(hb1_0), "savings": str(hb2_0)},
            "deltaSql": {"checking": str(b1_1 - b1_0), "savings": str(b2_1 - b2_0), "journals": j_1 - j_0},
            "afterHttp": {"checking": str(hb1_1), "savings": str(hb2_1)},
            "reconciled": (
                sc == 200
                and j_1 - j_0 == 1
                and b1_1 - b1_0 == Decimal("-25.00")
                and b2_1 - b2_0 == Decimal("25.00")
                and hb1_1 == b1_1
                and hb2_1 == b2_1
                and tot_1 == Decimal("0")
            ),
        }

        # 4. Concurrent same-direction transfers (12 x 10.00 USD Checking -> Savings).
        b1_0, b2_0, tot_0, j_0 = _sql_balances(db)
        max_jid_0 = db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM transaction_journals"
        ).fetchone()[0]
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            barrier = threading.Barrier(12)
            futs = [
                pool.submit(_post_transfer, base_url, headers, 1, 2, "10.00", f"ConcFwd-{i}", False, barrier)
                for i in range(12)
            ]
            res_fwd = [f.result() for f in futs]
        sc_fwd: dict[str, int] = {}
        for s, _ in res_fwd:
            sc_fwd[str(s)] = sc_fwd.get(str(s), 0) + 1
        k_fwd = sc_fwd.get("200", 0)
        b1_1, b2_1, tot_1, j_1 = _sql_balances(db)
        hb1_1, hb2_1 = _http_balance(client, 1), _http_balance(client, 2)
        expected_d = Decimal("10.00") * k_fwd
        dirty_fwd = db.execute(
            "SELECT count(*) FROM transactions WHERE transaction_journal_id > %s AND balance_dirty = true",
            (max_jid_0,),
        ).fetchone()[0]
        null_bal_fwd = db.execute(
            "SELECT count(*) FROM transactions WHERE transaction_journal_id > %s AND (balance_before IS NULL OR balance_after IS NULL)",
            (max_jid_0,),
        ).fetchone()[0]
        out["concurrent_same_dir_transfers"] = {
            "requests": 12,
            "statusCounts": sc_fwd,
            "sampleError": next((m for s, m in res_fwd if s != 200), None),
            "journalDelta": j_1 - j_0,
            "deltaSql": {"checking": str(b1_1 - b1_0), "savings": str(b2_1 - b2_0)},
            "expectedDelta": str(expected_d),
            "httpMatchesSql": hb1_1 == b1_1 and hb2_1 == b2_1,
            "globalSum": str(tot_1),
            "newLegRowsDirty": int(dirty_fwd),
            "newLegRowsNullRunningBal": int(null_bal_fwd),
            "reconciled": (
                k_fwd == len(res_fwd)
                and j_1 - j_0 == k_fwd
                and b1_1 - b1_0 == -expected_d
                and b2_1 - b2_0 == expected_d
                and hb1_1 == b1_1
                and hb2_1 == b2_1
                and tot_1 == Decimal("0")
            ),
        }

        # 5. Concurrent opposite-direction transfers (6 x 7.50 1->2, 6 x 3.25 2->1).
        b1_0, b2_0, tot_0, j_0 = _sql_balances(db)
        jobs = [(1, 2, "7.50", f"OppFwd-{i}") for i in range(6)] + [
            (2, 1, "3.25", f"OppRev-{i}") for i in range(6)
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            barrier = threading.Barrier(12)
            futs = [
                pool.submit(_post_transfer, base_url, headers, s, d, amt, desc, False, barrier)
                for s, d, amt, desc in jobs
            ]
            res_opp = [(jobs[i][0], *f.result()) for i, f in enumerate(futs)]
        fwd_ok = sum(1 for src, st, _ in res_opp if src == 1 and st == 200)
        rev_ok = sum(1 for src, st, _ in res_opp if src == 2 and st == 200)
        opp_sc: dict[str, int] = {}
        for _, st, _ in res_opp:
            opp_sc[str(st)] = opp_sc.get(str(st), 0) + 1
        b1_1, b2_1, tot_1, j_1 = _sql_balances(db)
        hb1_1, hb2_1 = _http_balance(client, 1), _http_balance(client, 2)
        expected_b1_delta = (Decimal("3.25") * rev_ok) - (Decimal("7.50") * fwd_ok)
        out["concurrent_opposite_dir_transfers"] = {
            "requests": 12,
            "statusCounts": opp_sc,
            "fwdAccepted": fwd_ok,
            "revAccepted": rev_ok,
            "journalDelta": j_1 - j_0,
            "deltaSql": {"checking": str(b1_1 - b1_0), "savings": str(b2_1 - b2_0)},
            "expectedCheckingDelta": str(expected_b1_delta),
            "httpMatchesSql": hb1_1 == b1_1 and hb2_1 == b2_1,
            "globalSum": str(tot_1),
            "reconciled": (
                fwd_ok + rev_ok == len(jobs)
                and j_1 - j_0 == fwd_ok + rev_ok
                and b1_1 - b1_0 == expected_b1_delta
                and b2_1 - b2_0 == -expected_b1_delta
                and hb1_1 == b1_1
                and hb2_1 == b2_1
                and tot_1 == Decimal("0")
            ),
        }

        # 6. One distinct description per trial, held constant within a trial.
        for trial in ("sequential", "concurrent_1", "concurrent_2", "concurrent_3"):
            desc = "DupRace-" + trial
            args = (base_url, headers, 1, 2, "5.00", desc, True)
            b1_0, b2_0, _, j_0 = _sql_balances(db)
            if trial == "sequential":
                results = [_post_transfer(*args) for _ in range(4)]
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    barrier = threading.Barrier(4)
                    futures = [pool.submit(_post_transfer, *args, barrier) for _ in range(4)]
                    results = [f.result() for f in futures]
            b1, b2, total, count = _sql_balances(db)
            rows, hashes = db.execute("""
                SELECT count(j.id), count(DISTINCT m.data)
                FROM transaction_journals j
                JOIN journal_meta m ON m.transaction_journal_id = j.id
                WHERE j.description = %s AND m.name = 'import_hash_v2'
                AND j.deleted_at IS NULL
            """, (desc,)).fetchone()
            out["duplicate_" + trial] = {
                "statuses": [status for status, _ in results],
                "journalDelta": count - j_0,
                "hashRows": rows,
                "distinctHashes": hashes,
                "deltaChecking": str(b1 - b1_0),
                "deltaSavings": str(b2 - b2_0),
                "globalSum": str(total),
                "httpMatchesSql": (_http_balance(client, 1), _http_balance(client, 2)) == (b1, b2),
                "singleInserted": count - j_0 == 1,
            }
    return out


def main() -> None:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf8"))
    headers = _auth_headers()
    pg, pg_version = ensure_postgres(cfg.postgres)
    drop_managed_db(pg, DB_NAME)
    create_managed_db(pg, DB_NAME, role="tmp")
    try:
        _seed_temp_db(pg, DB_NAME)
        with psycopg.connect(build_dsn(pg), autocommit=True) as observer:
            observer.execute(f"ALTER DATABASE {DB_NAME} SET log_statement='all'")
            observer.execute(f"ALTER DATABASE {DB_NAME} SET log_temp_files=0")
            observer.execute(f"ALTER DATABASE {DB_NAME} SET log_parameter_max_length=0")
            try:
                with start_app(cfg.app, pg, DB_NAME, APP) as server, psycopg.connect(
                    build_dsn(pg, DB_NAME), autocommit=True
                ) as db:
                    result = audit(server.base_url, headers, db, observer, pg.container_name)
                    result["pgVersion"] = pg_version
                    out_dir = HERE / ".dbcheck"
                    out_dir.mkdir(exist_ok=True)
                    (out_dir / "audit.json").write_text(json.dumps(result, indent=2), encoding="utf8")
                    print(json.dumps(result, indent=2))
            finally:
                cleanup_container(APP_CONTAINER)
    finally:
        drop_managed_db(pg, DB_NAME)


if __name__ == "__main__":
    main()
