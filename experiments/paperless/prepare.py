"""Prepare the local Paperless-ngx v3.6.3 checkout. Upstream code is never patched."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-paperless"
PY = APP / ".venv/Scripts/python.exe"
REV = "53e5bf00b0c128b4b97abf112851c0448d22293c"
PG_CONTAINER = "dbcheck-paperless-pg16"
PG_PORT = 55441

# Tag IDs assume a fresh migrated database seeded by target.py (TAG_SPECS order).
FLOW_SPECS = [
    ("docs_all", "/api/documents/", "dual_limit"),
    ("docs_tags_all", "/api/documents/?tags__id__all=1,2", "dual_limit"),
    ("docs_tags_all_3", "/api/documents/?tags__id__all=1,2,3", "dual_limit"),
    ("docs_tags_in", "/api/documents/?tags__id__in=1,2,3", "dual_limit"),
    ("docs_tags_none", "/api/documents/?tags__id__none=1,2", "dual_limit"),
    ("docs_inbox", "/api/documents/?is_in_inbox=true", "dual_limit"),
    ("docs_tag_name", "/api/documents/?tags__name__icontains=grp-", "dual_limit"),
    ("tags_list", "/api/tags/", "dual_limit"),
]


def prepare() -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected Paperless-ngx v3.6.3 ({REV}), got {head}")
    if not PY.is_file():
        raise RuntimeError("Install Paperless-ngx Windows dependencies in ../dbcheck-paperless/.venv first")

    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Existing dbcheck.config.json or dbcheck.flows.json found; reuse it")

    cmd = f'"{PY}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": PG_CONTAINER, "port": PG_PORT},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 90000,
            "healthPath": "/accounts/login/",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 180000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2), encoding="utf8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        headers = {"Authorization": "Token " + secrets.token_hex(20)}
        flow_list = [
            {
                "id": fid,
                "steps": [
                    {
                        "id": "list",
                        "method": "GET",
                        "path": path,
                        "headers": headers,
                        "attack": {
                            "mode": mode,
                            "limitParam": "page_size",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            }
            for fid, path, mode in FLOW_SPECS
        ]
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": flow_list}, indent=2),
            encoding="utf8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        flows.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
