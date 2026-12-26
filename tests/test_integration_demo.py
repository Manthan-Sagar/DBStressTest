"""End-to-end integration test running dbcheck init + run against demo-app on PG 16."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP = ROOT / "demo-app"


def _docker_available() -> bool:
    try:
        res = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


@pytest.mark.skipif(not _docker_available(), reason="Docker daemon not running")
def test_demo_app_detects_all_six_bugs() -> None:
    # Ensure init works and produces dbcheck.config.json + dbcheck.init.md.
    init_res = subprocess.run(
        [sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(DEMO_APP)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert init_res.returncode == 0, f"init failed:\n{init_res.stdout}\n{init_res.stderr}"
    brief = (DEMO_APP / "dbcheck.init.md").read_text(encoding="utf-8")
    assert "schemaHash:" in brief
    assert "orders" in brief
    assert "wallets" in brief
    assert (DEMO_APP / "dbcheck.flows.json").is_file()

    # Run all 4 suites against demo-app with 2000 root rows (42,200 total, 8k orders).
    run_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbcheck.cli",
            "run",
            "--repo",
            str(DEMO_APP),
            "--suites",
            "s1,s2,s3,s4",
            "--scale",
            "2000",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert run_res.returncode == 1, f"expected findings exit 1, got {run_res.returncode}:\n{run_res.stdout}\n{run_res.stderr}"
    assert run_res.stdout.strip(), run_res.stderr[-1500:]
    packet = json.loads(run_res.stdout)
    assert packet["status"] == "FAIL"
    classes = {b["id"].rsplit("_", 1)[0] for b in packet["bugs"]}
    assert "lost_update" in classes
    assert "deadlock_40p01" in classes
    deadlock = next(b for b in packet["bugs"] if b["id"].startswith("deadlock_40p01_"))
    assert "PostgreSQL deadlock evidence" in deadlock["evidence"]
    assert "n_plus_one" in classes
    assert "seq_scan_missing_index" in classes
    assert "idle_in_tx_leak" in classes
    assert "boundary_500" in classes
    assert "cascade_wipe" in classes


@pytest.mark.skipif(not _docker_available(), reason="Docker daemon not running")
def test_catalog_ignores_indexed_materialized_views():
    import psycopg
    from dbcheck.config.schema import PostgresConfig
    from dbcheck.introspect.pg_catalog import introspect_schema
    from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
    from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

    pg, _ = ensure_postgres(PostgresConfig())
    name = "dbcheck_tmp_catalog"
    drop_managed_db(pg, name)
    create_managed_db(pg, name, role="catalog")
    try:
        dsn = build_dsn(pg, name)
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE TABLE events (id integer PRIMARY KEY)")
            conn.execute("CREATE MATERIALIZED VIEW dashboard AS SELECT id FROM events")
            conn.execute("CREATE UNIQUE INDEX dashboard_idx ON dashboard(id)")
        schema = introspect_schema(dsn)
        assert set(schema.tables) == {"events"}
        assert [idx.name for idx in schema.tables["events"].indexes] == ["events_pkey"]
    finally:
        drop_managed_db(pg, name)
