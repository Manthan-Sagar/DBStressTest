"""Prepare the local Miniflux checkout. Test application code is never patched."""
from pathlib import Path
import json
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-miniflux"
REV = "61f750bf457f20be6b70cf63183a68f6ebbf97b7"
LISTS = {
    "all": "/v1/entries?order=published_at&direction=desc",
    "unread": "/v1/entries?order=published_at&direction=desc&status=unread",
    "feed": "/v1/feeds/1/entries?order=published_at&direction=desc",
}
STAR = "/v1/entries/1/star"


def prepare():
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip() != REV:
        raise RuntimeError("Expected Miniflux 2.3.7")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")
    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-miniflux-pg16", "port": 55434},
        "app": {"startCommand": cmd + " serve", "startupTimeoutMs": 60000,
                "healthPath": "/healthcheck"},
        "migrations": {"command": cmd + " migrate", "timeoutMs": 120000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2), encoding="utf8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", APP], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        headers = {"X-Auth-Token": secrets.token_hex(32)}
        checks = []
        for name, path in LISTS.items():
            for attack in [{"mode": "pagination", "resultsPath": "entries"},
                           {"mode": "dual_limit"}]:
                checks.append({"id": name + "_" + attack["mode"], "steps": [
                    {"id": "list", "path": path, "method": "GET", "headers": headers,
                     "attack": attack}]})
        checks.append({"id": "star_twice", "steps": [
            {"id": "star", "path": STAR, "method": "PUT", "headers": headers,
             "setupSql": "UPDATE entries SET starred=false WHERE id=1 AND user_id=1",
             "expectStatus": [204], "attack": {"mode": "same_key_burst", "concurrency": 2}}],
            "invariants": [{"id": "two_toggles_cancel", "sql":
                "SELECT starred FROM entries WHERE id=1 AND user_id=1", "expect": False}]})
        flows.write_text(json.dumps({"schemaHash": digest, "flows": checks}, indent=2), encoding="utf8")
    except BaseException:
        config.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
