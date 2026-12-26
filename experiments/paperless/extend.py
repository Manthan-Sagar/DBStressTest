"""Add numbered unique-ID pagination checks to ../dbcheck-paperless/dbcheck.flows.json."""
import json
from pathlib import Path

FLOW_FILE = Path(__file__).resolve().parents[3] / "dbcheck-paperless" / "dbcheck.flows.json"


def extend(flows: list[dict]) -> list[dict]:
    by_id = {f["id"]: f for f in flows}
    headers = by_id["docs_all"]["steps"][0]["headers"]
    targets = [
        ("docs_all_pages", "/api/documents/"),
        ("docs_tags_all_pages", "/api/documents/?tags__id__all=1,2"),
        ("docs_tags_in_pages", "/api/documents/?tags__id__in=1,2,3"),
        ("docs_inbox_pages", "/api/documents/?is_in_inbox=true"),
        ("docs_tag_name_pages", "/api/documents/?tags__name__icontains=grp-"),
    ]
    for fid, path in targets:
        by_id[fid] = {
            "id": fid,
            "steps": [{
                "id": "pages",
                "method": "GET",
                "path": path,
                "headers": headers,
                "attack": {
                    "mode": "pagination",
                    "pageParam": "page",
                    "limitParam": "page_size",
                    "resultsPath": "results",
                    "identity": "id",
                    "uniqueIds": True,
                    "pageSize": 25,
                    "maxPages": 4,
                },
            }],
        }
    return list(by_id.values())


if __name__ == "__main__":
    payload = json.loads(FLOW_FILE.read_bytes())
    payload["flows"] = extend(payload["flows"])
    FLOW_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf8")
