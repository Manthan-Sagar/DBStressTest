"""Independent SQL/HTTP audit for PLANKA v2.3.1 (run only after engine freeze)."""
from __future__ import annotations

import concurrent.futures
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

import httpx
import psycopg

from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.safety import SafetyError, has_marker_sync
from dbcheck.runtime.template_db import (
    apply_migrations,
    create_managed_db,
    drop_managed_db,
    freeze_template,
)
from dbcheck.seed.custom import run_custom_seed

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-planka"
NAME = "dbcheck_tmp_planka_audit"
TPL_EMPTY = "dbcheck_tpl_empty"
TPL_SCALE = "dbcheck_tpl_scale"

sys.path.insert(0, str(HERE))
import target  # noqa: E402


def ensure_scale_template(pg_cfg, cfg: DbcheckConfig) -> int:
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s AND datistemplate AND NOT datallowconn",
            (TPL_SCALE,),
        ).fetchone()
    if exists and "--reseed" not in sys.argv:
        with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
            conn.execute(f"ALTER DATABASE {TPL_SCALE} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true")
        try:
            if not has_marker_sync(lambda d: build_dsn(pg_cfg, d), TPL_SCALE):
                raise SafetyError(f"Refusing to alter unmarked template database {TPL_SCALE}")
            with psycopg.connect(build_dsn(pg_cfg, TPL_SCALE), autocommit=True) as db:
                return int(db.execute("SELECT COUNT(*) FROM card").fetchone()[0])
        finally:
            freeze_template(pg_cfg, TPL_SCALE)

    drop_managed_db(pg_cfg, TPL_EMPTY)
    create_managed_db(pg_cfg, TPL_EMPTY, role="tpl_empty")
    apply_migrations(
        pg_cfg,
        TPL_EMPTY,
        APP,
        sql_dir=cfg.migrations.sql_dir,
        command=cfg.migrations.command,
        timeout_ms=cfg.migrations.timeout_ms,
    )
    freeze_template(pg_cfg, TPL_EMPTY)

    drop_managed_db(pg_cfg, TPL_SCALE)
    create_managed_db(pg_cfg, TPL_SCALE, role="tpl_scale", template=TPL_EMPTY)
    run_custom_seed(
        pg_cfg,
        TPL_SCALE,
        APP,
        cfg.seed.custom_seed_command,
        "scale",
        cfg.seed.scale_rows_per_root_table,
        cfg.seed.prng_seed,
    )
    freeze_template(pg_cfg, TPL_SCALE)
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        conn.execute(f"ALTER DATABASE {TPL_SCALE} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true")
    try:
        with psycopg.connect(build_dsn(pg_cfg, TPL_SCALE), autocommit=True) as db:
            return int(db.execute("SELECT COUNT(*) FROM card").fetchone()[0])
    finally:
        freeze_template(pg_cfg, TPL_SCALE)


def _trace_get(client: httpx.Client, observer: psycopg.Connection, container: str, path: str) -> dict:
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.get(path)
    resp.raise_for_status()
    payload = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")

    combined = ""
    for tail in ("4000", "150000"):
        raw = subprocess.run(
            ["docker", "logs", "--tail", tail, container],
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        combined = raw.stdout + "\n" + raw.stderr
        if token + "start" in combined and token + "end" in combined:
            break
    assert token + "start" in combined and token + "end" in combined
    segment = combined.split(token + "start")[-1].split(token + "end")[0]
    verbs = re.findall(
        r"LOG:\s+(?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
        segment,
        re.I,
    )
    if not verbs:
        raise RuntimeError(f"No SQL captured for {path}")
    temp_files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    cards = payload.get("included", {}).get("cards", [])
    return {
        "status": resp.status_code,
        "cardCount": len(cards),
        "statementCount": len(verbs),
        "statements": verbs,
        "tempFileBytes": temp_files,
    }


def _patch_card(
    base_url: str,
    headers: dict[str, str],
    card_id: int,
    list_id: int,
    position: float,
) -> tuple[int, int, str]:
    with httpx.Client(base_url=base_url, headers=headers, timeout=20, trust_env=False) as client:
        resp = client.patch(
            f"/api/cards/{card_id}",
            json={"listId": str(list_id), "position": position},
        )
        return card_id, resp.status_code, resp.text[:160]


def _board_membership(client: httpx.Client, board_id: int) -> dict[int, tuple[int, float | None, bool]]:
    resp = client.get(f"/api/boards/{board_id}")
    resp.raise_for_status()
    cards = resp.json()["included"]["cards"]
    return {
        int(card["id"]): (int(card["listId"]), card.get("position"), bool(card.get("isClosed")))
        for card in cards
    }


def main() -> int:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
    flows = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf-8"))
    headers = dict(flows["flows"][0]["steps"][0]["headers"])

    pg, pg_version = ensure_postgres(cfg.postgres)
    ensure_scale_template(pg, cfg)

    drop_managed_db(pg, NAME)
    create_managed_db(pg, NAME, template=TPL_SCALE)
    try:
        with psycopg.connect(build_dsn(pg), autocommit=True) as observer:
            for setting in (
                "log_statement='all'",
                "log_temp_files=0",
                "log_parameter_max_length=0",
            ):
                observer.execute(f"ALTER DATABASE {NAME} SET {setting}")

            with start_app(cfg.app, pg, NAME, APP) as server, psycopg.connect(
                build_dsn(pg, NAME), autocommit=True
            ) as db, httpx.Client(
                base_url=server.base_url, headers=headers, timeout=30, trust_env=False
            ) as client:
                bootstrap = httpx.get(server.base_url + "/api/bootstrap", timeout=5, trust_env=False)
                bootstrap.raise_for_status()
                unauth_status = httpx.get(
                    server.base_url + f"/api/boards/{target.BOARD_ID}",
                    timeout=5,
                    trust_env=False,
                ).status_code

                counts = {
                    tbl: int(db.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                    for tbl in ("user_account", "project", "board", "list", "label", "card", "card_label")
                }

                # Warm connection pool.
                client.get(f"/api/boards/{target.BOARD_ID}").raise_for_status()

                reads = {
                    "board_show": _trace_get(client, observer, pg.container_name, f"/api/boards/{target.BOARD_ID}"),
                    "list_todo": _trace_get(client, observer, pg.container_name, f"/api/lists/{target.LIST_TODO_ID}"),
                }

                # 1. Control sequential move (card 100001: 1001 -> 1003 Done -> 1001 To Do).
                ctrl_done = client.patch(
                    f"/api/cards/{target.MOVE_CARD_1_ID}",
                    json={"listId": str(target.LIST_DONE_ID), "position": 65536},
                )
                ctrl_done.raise_for_status()
                state_done = db.execute(
                    "SELECT list_id, is_closed FROM card WHERE id = %s", (target.MOVE_CARD_1_ID,)
                ).fetchone()
                ctrl_back = client.patch(
                    f"/api/cards/{target.MOVE_CARD_1_ID}",
                    json={"listId": str(target.LIST_TODO_ID), "position": 65536},
                )
                ctrl_back.raise_for_status()
                state_back = db.execute(
                    "SELECT list_id, is_closed FROM card WHERE id = %s", (target.MOVE_CARD_1_ID,)
                ).fetchone()

                # 2. Concurrent conflicting moves of one card across lists 1001, 1002, 1003.
                same_card_rounds = 0
                same_card_http_mismatch = 0
                same_card_closed_mismatch = 0
                same_card_dup_positions = 0
                final_lists: dict[str, int] = {}
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    for _ in range(8):
                        db.execute(
                            "UPDATE card SET list_id = %s, is_closed = false, position = 65536.0 WHERE id = %s",
                            (target.LIST_TODO_ID, target.MOVE_CARD_1_ID),
                        )
                        futs = [
                            pool.submit(_patch_card, server.base_url, headers, target.MOVE_CARD_1_ID, lid, 65536.0)
                            for lid in (target.LIST_TODO_ID, target.LIST_IN_PROGRESS_ID, target.LIST_DONE_ID)
                        ]
                        res = [f.result() for f in futs]
                        sql_row = db.execute(
                            "SELECT list_id, is_closed FROM card WHERE id = %s", (target.MOVE_CARD_1_ID,)
                        ).fetchone()
                        sql_list, sql_closed = int(sql_row[0]), bool(sql_row[1])
                        final_lists[str(sql_list)] = final_lists.get(str(sql_list), 0) + 1
                        http_map = _board_membership(client, target.BOARD_ID)
                        http_entry = http_map.get(target.MOVE_CARD_1_ID)
                        if not http_entry or http_entry[0] != sql_list or http_entry[2] != sql_closed:
                            same_card_http_mismatch += 1
                        if (sql_list == target.LIST_DONE_ID) != sql_closed:
                            same_card_closed_mismatch += 1
                        dups = int(
                            db.execute(
                                """
                                SELECT COALESCE(SUM(cnt - 1), 0) FROM (
                                    SELECT list_id, position, COUNT(*) AS cnt
                                    FROM card WHERE board_id = %s AND position IS NOT NULL
                                    GROUP BY list_id, position HAVING COUNT(*) > 1
                                ) d
                                """,
                                (target.BOARD_ID,),
                            ).fetchone()[0]
                        )
                        if dups > 0:
                            same_card_dup_positions += 1
                        if all(s == 200 for _, s, _ in res):
                            same_card_rounds += 1

                # 3. Concurrent moves of 12 distinct cards into list 1002 at identical position 65536.
                card_ids = [target.PRIMARY_CARD_BASE + i for i in range(10, 22)]
                db.execute(
                    "UPDATE card SET list_id = %s, is_closed = false WHERE id = ANY(%s)",
                    (target.LIST_TODO_ID, card_ids),
                )
                with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                    futs = [
                        pool.submit(_patch_card, server.base_url, headers, cid, target.LIST_IN_PROGRESS_ID, 65536.0)
                        for cid in card_ids
                    ]
                    multi_res = [f.result() for f in futs]
                sql_multi = db.execute(
                    "SELECT id, list_id, position, is_closed FROM card WHERE id = ANY(%s) ORDER BY id",
                    (card_ids,),
                ).fetchall()
                http_map = _board_membership(client, target.BOARD_ID)
                dup_positions_in_target = int(
                    db.execute(
                        "SELECT COUNT(*) - COUNT(DISTINCT position) FROM card WHERE list_id = %s",
                        (target.LIST_IN_PROGRESS_ID,),
                    ).fetchone()[0]
                )
                board_total = int(
                    db.execute("SELECT COUNT(*) FROM card WHERE board_id = %s", (target.BOARD_ID,)).fetchone()[0]
                )

                result = {
                    "target": "plankanban/planka v2.3.1",
                    "commit": "27219fd3635e695b2ec4e2a9d9ed6bec6560370f",
                    "pgVersion": pg_version,
                    "port": pg.port,
                    "bootstrap": bootstrap.json(),
                    "unauthStatus": unauth_status,
                    "counts": counts,
                    "reads": reads,
                    "sequentialControl": {
                        "afterMoveToDone": {"listId": int(state_done[0]), "isClosed": bool(state_done[1])},
                        "afterMoveToTodo": {"listId": int(state_back[0]), "isClosed": bool(state_back[1])},
                    },
                    "concurrentSameCard": {
                        "rounds": 8,
                        "all200Rounds": same_card_rounds,
                        "httpSqlMismatches": same_card_http_mismatch,
                        "closedFlagMismatches": same_card_closed_mismatch,
                        "roundsWithDuplicatePositions": same_card_dup_positions,
                        "finalListCounts": final_lists,
                    },
                    "concurrentDistinctCardsSamePosition": {
                        "cards": len(card_ids),
                        "all200": all(s == 200 for _, s, _ in multi_res),
                        "allInTargetListSql": all(int(r[1]) == target.LIST_IN_PROGRESS_ID for r in sql_multi),
                        "allInTargetListHttp": all(
                            http_map.get(int(r[0]), (None,))[0] == target.LIST_IN_PROGRESS_ID for r in sql_multi
                        ),
                        "duplicatePositionsInTargetList": dup_positions_in_target,
                        "boardCardCount": board_total,
                    },
                }

        (HERE / "observations.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        target.stop_server()
        drop_managed_db(pg, NAME)


if __name__ == "__main__":
    raise SystemExit(main())
