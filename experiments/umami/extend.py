"""Add tied-timestamp events pagination check to ../dbcheck-umami/dbcheck.flows.json."""
import json
from pathlib import Path

FLOW_FILE = Path(__file__).resolve().parents[3] / "dbcheck-umami" / "dbcheck.flows.json"
WEBSITE_ID = "11111111-1111-4111-8111-111111111111"
TIED_MS = 1781524800000  # 2026-06-15T12:00:00Z


def extend(flows: list[dict]) -> list[dict]:
    by_id = {f["id"]: f for f in flows}
    headers = by_id["events_dual_limit"]["steps"][0]["headers"]
    by_id["events_tied_pages"] = {
        "id": "events_tied_pages",
        "steps": [{
            "id": "pages",
            "method": "GET",
            "path": f"/api/websites/{WEBSITE_ID}/events?startAt={TIED_MS}&endAt={TIED_MS}",
            "headers": headers,
            "attack": {
                "mode": "pagination",
                "pageParam": "page",
                "limitParam": "pageSize",
                "resultsPath": "data",
                "identity": "id",
                "uniqueIds": True,
                "pageSize": 30,
                "maxPages": 4,
            },
        }],
    }
    return list(by_id.values())


if __name__ == "__main__":
    payload = json.loads(FLOW_FILE.read_bytes())
    payload["flows"] = extend(payload["flows"])
    FLOW_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf8")
