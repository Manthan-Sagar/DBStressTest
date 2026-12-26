"""Run frozen dbcheck against the 8-bug / 4-control mutation suite and score TP/FP/FN."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPO = ROOT.parent / "dbcheck-mutation-suite"

GROUND_TRUTH_BUGS = {
    "tags_any_bug": "missing DISTINCT (duplicate rows + inflated total)",
    "cursor_skip_bug": "off-by-one keyset cursor skips 1 row per page",
    "redeem_bug": "check-then-insert TOCTOU race",
    "deadlock_bug": "opposite-order lock deadlock (40P01)",
    "search_n1_bug": "POST JSON-body limit N+1",
    "soft_delete_bug": "list leaks soft-deleted rows",
    "wrong_total_bug": "API total inflated by +42 with unique rows",
    "debit_bug": "read-modify-write lost update",
}

CONTROLS = {"tags_any_clean", "cursor_clean", "redeem_clean", "deadlock_clean"}


def setup_repo() -> Path:
    REPO.mkdir(exist_ok=True)
    if not (REPO / ".git").exists():
        (REPO / "README.md").write_text("mutation suite\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(REPO), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(REPO), "add", "README.md"], check=True)
        subprocess.run(
            ["git", "-C", str(REPO), "-c", "user.name=bench", "-c", "user.email=bench@local", "commit", "-qm", "init"],
            check=True,
        )
    mig = REPO / "migrations"
    mig.mkdir(exist_ok=True)
    (mig / "001_init.sql").write_text((HERE / "schema.sql").read_text(encoding="utf-8"), encoding="utf-8")
    (REPO / "app.py").write_text((HERE / "app.py").read_text(encoding="utf-8"), encoding="utf-8")
    cmd = f'"{sys.executable}" -m uvicorn app:app --host 127.0.0.1 --port {{PORT}}'
    cfg = {
        "postgres": {"containerName": "dbcheck-pg16", "port": 55432},
        "app": {"startCommand": cmd, "healthPath": "/health", "startupTimeoutMs": 20000},
        "migrations": {"sqlDir": "migrations", "timeoutMs": 30000},
        "seed": {"customSeedCommand": f'"{sys.executable}" -c "print(\'preseeded\')"', "scaleRowsPerRootTable": 500},
    }
    (REPO / "dbcheck.config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(REPO)], check=True)
    brief = (REPO / "dbcheck.init.md").read_text(encoding="utf-8")
    digest = re.search(r"schemaHash: `(sha256:\w+)`", brief)[1]
    flows = [
        {
            "id": "tags_any_bug",
            "steps": [{"id": "p", "method": "GET", "path": "/items/tags-any-bug",
                       "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "page_size", "resultsPath": "results", "identity": "id", "uniqueIds": True, "pageSize": 20, "maxPages": 4}}],
        },
        {
            "id": "tags_any_clean",
            "steps": [{"id": "p", "method": "GET", "path": "/items/tags-any-clean",
                       "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "page_size", "resultsPath": "results", "identity": "id", "uniqueIds": True, "pageSize": 20, "maxPages": 4,
                                  "totalPath": "total", "totalSql": "SELECT count(*) FROM items i WHERE i.deleted_at IS NULL AND EXISTS (SELECT 1 FROM item_tags it WHERE it.item_id = i.id AND it.tag_id IN (1, 2))"}}],
        },
        {
            "id": "cursor_skip_bug",
            "steps": [{"id": "p", "method": "GET", "path": "/feed/cursor-skip-bug",
                       "attack": {"mode": "pagination", "cursorParam": "cursor", "cursorPath": "paging.next", "limitParam": "limit", "resultsPath": "results", "identity": "id", "uniqueIds": True, "pageSize": 20, "maxPages": 4,
                                  "expectedIdsSql": "SELECT id FROM items WHERE deleted_at IS NULL ORDER BY id DESC"}}],
        },
        {
            "id": "cursor_clean",
            "steps": [{"id": "p", "method": "GET", "path": "/feed/cursor-clean",
                       "attack": {"mode": "pagination", "cursorParam": "cursor", "cursorPath": "paging.next", "limitParam": "limit", "resultsPath": "results", "identity": "id", "uniqueIds": True, "pageSize": 20, "maxPages": 4,
                                  "expectedIdsSql": "SELECT id FROM items WHERE deleted_at IS NULL ORDER BY id DESC"}}],
        },
        {
            "id": "redeem_bug",
            "steps": [{"id": "r", "method": "POST", "path": "/coupons/redeem-bug",
                       "body": {"code": "C-${rand}", "user_id": 1},
                       "setupSql": "DELETE FROM coupon_redemptions",
                       "expectStatus": [200, 409],
                       "attack": {"mode": "same_key_burst", "concurrency": 6, "invariantClass": "invariant_violation"}}],
            "invariants": [{"id": "one_redemption", "sql": "SELECT count(*) FROM coupon_redemptions", "expect": 1}],
        },
        {
            "id": "redeem_clean",
            "steps": [{"id": "r", "method": "POST", "path": "/coupons/redeem-clean",
                       "body": {"code": "C-${rand}", "user_id": 1},
                       "setupSql": "DELETE FROM coupon_redemptions_safe",
                       "expectStatus": [200, 409],
                       "attack": {"mode": "same_key_burst", "concurrency": 6, "invariantClass": "invariant_violation"}}],
            "invariants": [{"id": "one_redemption", "sql": "SELECT count(*) FROM coupon_redemptions_safe", "expect": 1}],
        },
        {
            "id": "deadlock_bug",
            "steps": [{"id": "t", "method": "POST", "path": "/transfers/deadlock-bug",
                       "setupSql": "UPDATE wallets SET balance = 10000",
                       "expectStatus": [200, 500],
                       "attack": {"mode": "deadlock_pair", "trials": 6, "pairBodyA": {"src": 1, "dst": 2, "amount": 1}, "pairBodyB": {"src": 2, "dst": 1, "amount": 1}}}],
        },
        {
            "id": "deadlock_clean",
            "steps": [{"id": "t", "method": "POST", "path": "/transfers/deadlock-clean",
                       "setupSql": "UPDATE wallets SET balance = 10000",
                       "expectStatus": [200, 500],
                       "attack": {"mode": "deadlock_pair", "trials": 6, "pairBodyA": {"src": 1, "dst": 2, "amount": 1}, "pairBodyB": {"src": 2, "dst": 1, "amount": 1}}}],
        },
        {
            "id": "search_n1_bug",
            "steps": [{"id": "s", "method": "POST", "path": "/search/n1-bug",
                       "body": {"limit": 10},
                       "attack": {"mode": "dual_limit", "limitBodyPath": "limit", "resultsPath": "results", "smallLimit": 5, "largeLimit": 50}}],
        },
        {
            "id": "soft_delete_bug",
            "steps": [{"id": "p", "method": "GET", "path": "/items/soft-delete-bug",
                       "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "page_size", "resultsPath": "results", "identity": "id", "uniqueIds": True, "pageSize": 30, "maxPages": 4,
                                  "expectedIdsSql": "SELECT id FROM items WHERE deleted_at IS NULL ORDER BY id DESC"}}],
        },
        {
            "id": "wrong_total_bug",
            "steps": [{"id": "p", "method": "GET", "path": "/items/wrong-total-bug",
                       "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "page_size", "resultsPath": "results", "identity": "id", "uniqueIds": True, "pageSize": 20, "maxPages": 4,
                                  "totalPath": "total", "totalSql": "SELECT count(*) FROM items WHERE deleted_at IS NULL"}}],
        },
        {
            "id": "debit_bug",
            "steps": [{"id": "d", "method": "POST", "path": "/wallets/debit-bug",
                       "body": {"amount": 10},
                       "setupSql": "UPDATE wallets SET balance = 10000 WHERE id = 1",
                       "attack": {"mode": "same_key_burst", "concurrency": 6, "invariantClass": "lost_update"}}],
            "invariants": [{"id": "wallet_balance", "sql": "SELECT balance FROM wallets WHERE id = 1", "expect": 9940}],
        },
    ]
    (REPO / "dbcheck.flows.json").write_text(json.dumps({"schemaHash": digest, "flows": flows}, indent=2) + "\n", encoding="utf-8")
    return REPO


def main() -> int:
    repo = setup_repo()
    res = subprocess.run([sys.executable, "-m", "dbcheck.cli", "run", "--repo", str(repo), "--json"], cwd=ROOT, capture_output=True)
    packet = json.loads(res.stdout)
    archive = json.loads(Path(packet["full_log"]).read_text(encoding="utf-8"))
    flagged = {f["flow_id"]: f["finding_class"] for f in archive["findings"]}
    inconclusive = {p["flow"]: p["inconclusive"] for p in archive.get("probes", []) if p.get("inconclusive")}

    caught = sorted(k for k in GROUND_TRUTH_BUGS if k in flagged)
    missed = sorted(k for k in GROUND_TRUTH_BUGS if k not in flagged)
    false_pos = sorted(k for k in CONTROLS if k in flagged)
    report = {
        "engineTree": subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD:dbcheck"], text=True).strip(),
        "cliExit": res.returncode,
        "caught": {k: flagged[k] for k in caught},
        "missed": {k: {"bug": GROUND_TRUTH_BUGS[k], "inconclusive": inconclusive.get(k)} for k in missed},
        "falsePositives": {k: flagged[k] for k in false_pos},
        "summary": {"tp": len(caught), "fn": len(missed), "fp": len(false_pos), "controlsClean": len(CONTROLS) - len(false_pos), "totalBugs": len(GROUND_TRUTH_BUGS), "totalControls": len(CONTROLS)},
        "probes": archive.get("probes", []),
    }
    (HERE / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print("CAUGHT:", report["caught"])
    print("MISSED:", report["missed"])
    print("FALSE_POS:", report["falsePositives"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
