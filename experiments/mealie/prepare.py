"""Prepare the local Mealie v3.33.0 checkout for dbcheck. App source is never patched."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-mealie"
PY = APP / ".venv" / "Scripts" / "python.exe"
REV = "43922816a2b8a06c232a7c290e3f9bf58caa831b"
NS = uuid.UUID("8f5c02b2-5f93-4e2f-9d1a-6c52e90f3330")


def _det_uuid(label: str) -> str:
    raw = bytearray(hashlib.sha256(NS.bytes + label.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


ADMIN_ID = _det_uuid("admin-user")
FOOD_GARLIC_ID = _det_uuid("food-0")

# Dual-limit probes: Mealie uses perPage on list routes and limit on suggestions.
PROBES = [
    ("recipes_default", "/api/recipes", "perPage"),
    ("recipes_name_asc", "/api/recipes?orderBy=name&orderDirection=asc", "perPage"),
    ("recipes_search_garlic", "/api/recipes?search=garlic", "perPage"),
    ("recipes_tag_filter", "/api/recipes?tags=tag-0", "perPage"),
    ("recipes_food_filter", f"/api/recipes?foods={FOOD_GARLIC_ID}", "perPage"),
    ("organizers_tags", "/api/organizers/tags", "perPage"),
    ("foods_list", "/api/foods", "perPage"),
    ("recipes_suggestions", f"/api/recipes/suggestions?foods={FOOD_GARLIC_ID}&maxMissingFoods=12", "limit"),
]


def _ensure_local_secret() -> str:
    data_dir = APP / ".dbcheck" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    secret_file = data_dir / ".secret"
    if secret_file.is_file():
        existing = secret_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    secret = secrets.token_hex(32)
    secret_file.write_text(secret, encoding="utf-8")
    return secret


def _make_long_live_jwt(secret: str) -> str:
    script = (
        "import json, sys, jwt; "
        "from datetime import UTC, datetime, timedelta; "
        "now = datetime.now(UTC); "
        "tok = jwt.encode("
        "{'long_token': 'dbcheck', 'id': sys.argv[1], 'iss': 'mealie', 'iat': now, 'exp': now + timedelta(days=3650)}, "
        "sys.argv[2], algorithm='HS256'); "
        "print(tok)"
    )
    return subprocess.check_output([str(PY), "-c", script, ADMIN_ID, secret], text=True).strip()


def prepare() -> None:
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if rev != REV:
        raise RuntimeError(f"Expected Mealie v3.33.0 ({REV}), got {rev}")
    if not PY.is_file():
        raise RuntimeError("Install Mealie dependencies into ../dbcheck-mealie/.venv first")

    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Configuration already exists; remove dbcheck.config.json/dbcheck.flows.json to regenerate")

    secret = _ensure_local_secret()
    token = _make_long_live_jwt(secret)
    cmd = f'"{PY}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-mealie-pg16", "port": 55436},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 90000,
            "healthPath": "/api/app/about",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 180000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf-8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        headers = {"Authorization": f"Bearer {token}"}
        checks = [
            {
                "id": name,
                "steps": [
                    {
                        "id": "list",
                        "method": "GET",
                        "path": path,
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": limit_param,
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            }
            for name, path, limit_param in PROBES
        ]
        flows.write_text(json.dumps({"schemaHash": digest, "flows": checks}, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        config.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
