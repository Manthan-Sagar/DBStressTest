"""Prepare one blind app checkout strictly from public API docs + dbcheck init."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def _make_config(name: str, health_path: str, startup_ms: int = 90000) -> dict:
    cmd = f'"{sys.executable}" "{HERE / name / "target.py"}"'
    return {
        "postgres": {"containerName": "dbcheck-pg16", "port": 55432},
        "app": {"startCommand": cmd + " serve", "healthPath": health_path, "startupTimeoutMs": startup_ms},
        "migrations": {"command": cmd + " migrate", "timeoutMs": 120000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }


def _shlink_flows(app: Path) -> list[dict]:
    api_key = (app / ".dbcheck" / "api_key.txt").read_text(encoding="utf-8").strip()
    headers = {"X-Api-Key": api_key, "Accept": "application/json"}
    return [
        {
            "id": "short_urls_dual_limit",
            "steps": [{
                "id": "list", "method": "GET", "path": "/rest/v3/short-urls",
                "headers": headers,
                "attack": {"mode": "dual_limit", "limitParam": "itemsPerPage", "resultsPath": "shortUrls.data", "smallLimit": 5, "largeLimit": 50},
            }],
        },
        {
            "id": "short_urls_tags_any_dual_limit",
            "steps": [{
                "id": "list", "method": "GET", "path": "/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=any",
                "headers": headers,
                "attack": {"mode": "dual_limit", "limitParam": "itemsPerPage", "resultsPath": "shortUrls.data", "smallLimit": 5, "largeLimit": 50},
            }],
        },
        {
            "id": "short_urls_tags_any_pages",
            "steps": [{
                "id": "pages", "method": "GET", "path": "/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=any",
                "headers": headers,
                "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "itemsPerPage", "resultsPath": "shortUrls.data", "identity": "shortCode", "uniqueIds": True, "pageSize": 25, "maxPages": 4},
            }],
        },
        {
            "id": "short_urls_tags_all_pages",
            "steps": [{
                "id": "pages", "method": "GET", "path": "/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=all",
                "headers": headers,
                "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "itemsPerPage", "resultsPath": "shortUrls.data", "identity": "shortCode", "uniqueIds": True, "pageSize": 25, "maxPages": 4},
            }],
        },
        {
            "id": "short_urls_tied_pages",
            "steps": [{
                "id": "pages", "method": "GET", "path": "/rest/v3/short-urls?orderBy=dateCreated-DESC",
                "headers": headers,
                "attack": {"mode": "pagination", "pageParam": "page", "limitParam": "itemsPerPage", "resultsPath": "shortUrls.data", "identity": "shortCode", "uniqueIds": True, "pageSize": 25, "maxPages": 4},
            }],
        },
        {
            "id": "visits_dual_limit",
            "steps": [{
                "id": "visits", "method": "GET", "path": "/rest/v3/short-urls/code00001/visits",
                "headers": headers,
                "attack": {"mode": "dual_limit", "limitParam": "itemsPerPage", "resultsPath": "visits.data", "smallLimit": 5, "largeLimit": 50},
            }],
        },
        {
            "id": "tags_explain",
            "steps": [{
                "id": "tags", "method": "GET", "path": "/rest/v3/tags",
                "headers": headers,
                "attack": {"mode": "explain_probe"},
            }],
        },
        {
            "id": "custom_slug_race",
            "steps": [{
                "id": "create", "method": "POST", "path": "/rest/v3/short-urls",
                "headers": headers,
                "body": {"longUrl": "https://example.invalid/race", "customSlug": "race-${rand}"},
                "expectStatus": [200, 400, 409],
                "setupSql": "DELETE FROM short_urls WHERE starts_with(short_code, 'race-')",
                "attack": {"mode": "same_key_burst", "concurrency": 6, "invariantClass": "invariant_violation", "timeoutMs": 60000},
            }],
            "invariants": [
                {"id": "one_slug_row", "sql": "SELECT count(*) FROM short_urls WHERE starts_with(short_code, 'race-')", "expect": 1},
                {"id": "matches_accepted", "sql": "SELECT count(*) FROM short_urls WHERE starts_with(short_code, 'race-')", "expect": "${accepted}"},
            ],
        },
    ]


def _memos_flows(_app: Path) -> list[dict]:
    return [
        {
            "id": "memos_public_dual_limit",
            "steps": [{
                "id": "list", "method": "GET", "path": '/api/memos?filter=visibility=="PUBLIC"',
                "attack": {"mode": "dual_limit", "limitParam": "pageSize", "resultsPath": "memos", "smallLimit": 5, "largeLimit": 50},
            }],
        },
        {
            "id": "memos_public_cursor_pages",
            "steps": [{
                "id": "pages", "method": "GET", "path": '/api/memos?filter=visibility=="PUBLIC"',
                "attack": {
                    "mode": "pagination", "cursorParam": "pageToken", "cursorPath": "nextPageToken",
                    "limitParam": "pageSize", "resultsPath": "memos", "identity": "name",
                    "uniqueIds": True, "pageSize": 25, "maxPages": 6,
                },
            }],
        },
        {
            "id": "memos_list_explain",
            "steps": [{
                "id": "explain", "method": "GET", "path": "/api/memos",
                "attack": {"mode": "explain_probe"},
            }],
        },
    ]


def _fider_flows(app: Path) -> list[dict]:
    sec = json.loads((app / ".dbcheck" / "secrets.json").read_text(encoding="utf-8"))
    headers = {"Authorization": f"Bearer {sec['apiKey']}", "Content-Type": "application/json", "Accept": "application/json"}
    return [
        {
            "id": "posts_dual_limit",
            "steps": [{
                "id": "list", "method": "GET", "path": "/api/v1/posts",
                "headers": headers,
                "attack": {"mode": "dual_limit", "limitParam": "limit", "resultsPath": "$", "smallLimit": 5, "largeLimit": 50},
            }],
        },
        {
            "id": "posts_tags_dual_limit",
            "steps": [{
                "id": "list", "method": "GET", "path": "/api/v1/posts?tags=alpha,beta",
                "headers": headers,
                "attack": {"mode": "dual_limit", "limitParam": "limit", "resultsPath": "$", "smallLimit": 5, "largeLimit": 50},
            }],
        },
        {
            "id": "posts_explain",
            "steps": [{
                "id": "explain", "method": "GET", "path": "/api/v1/posts",
                "headers": headers,
                "attack": {"mode": "explain_probe"},
            }],
        },
        {
            "id": "vote_same_user_race",
            "steps": [{
                "id": "vote", "method": "POST", "path": "/api/v1/posts/1/votes",
                "headers": headers,
                "setupSql": "DELETE FROM post_votes WHERE post_id = 1",
                "expectStatus": [200, 400, 409],
                "attack": {"mode": "same_key_burst", "concurrency": 8, "invariantClass": "invariant_violation"},
            }],
            "invariants": [
                {"id": "one_vote_only", "sql": "SELECT count(*) FROM post_votes WHERE post_id = 1 AND user_id = 1", "expect": 1},
            ],
        },
        {
            "id": "vote_multi_user_burst",
            "steps": [{
                "id": "vote", "method": "POST", "path": "/api/v1/posts/2/votes",
                "headers": {**headers, "X-Fider-UserID": "${uid}"},
                "setupSql": "DELETE FROM post_votes WHERE post_id = 2",
                "expectStatus": [200],
                "attack": {
                    "mode": "same_key_burst", "concurrency": 8, "invariantClass": "invariant_violation",
                    "workerVars": [{"uid": str(i)} for i in range(2, 10)],
                },
            }],
            "invariants": [
                {"id": "all_votes_stored", "sql": "SELECT count(*) FROM post_votes WHERE post_id = 2", "expect": "${accepted}"},
            ],
        },
    ]


SPECS = {
    "shlink": ("/rest/health", _shlink_flows),
    "memos": ("/healthz", _memos_flows),
    "fider": ("/_health", _fider_flows),
}


def main() -> int:
    name = sys.argv[1]
    health, flow_fn = SPECS[name]
    app = ROOT.parent / f"dbcheck-blind-{name}"
    cfg_path = app / "dbcheck.config.json"
    cfg_path.write_text(json.dumps(_make_config(name, health), indent=2) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(app)], check=True)
    brief = (app / "dbcheck.init.md").read_text(encoding="utf-8")
    digest = re.search(r"schemaHash: `(sha256:\w+)`", brief)[1]
    flows = flow_fn(app)
    (app / "dbcheck.flows.json").write_text(
        json.dumps({"schemaHash": digest, "flows": flows}, indent=2) + "\n", encoding="utf-8",
    )
    print(f"PREPARED {name} flows={len(flows)} schemaHash={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
