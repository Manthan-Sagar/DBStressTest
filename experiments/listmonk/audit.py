"""Check live listmonk API responses against plain SQL on a separate clone. No suite code."""
import json
import re
import subprocess
import uuid

import httpx
import psycopg
from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db
from prepare import APP, HERE, LISTS

NAME = "dbcheck_tmp_listmonk_audit"
CFG = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf8"))
FLOWS = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf8"))
HEADERS = FLOWS["flows"][0]["steps"][0]["headers"]
PG, VERSION = ensure_postgres(CFG.postgres)

LIST_IDS = {
    "all": [],
    "solo": [5],
    "overlap": [3, 4],
    "overlap_created": [3, 4],
    "single_created": [3],
}


def sep(path: str) -> str:
    return "&" if "?" in path else "?"


def trace(client: httpx.Client, observer: psycopg.Connection, path: str, per_page: int) -> dict:
    token = uuid.uuid4().hex

    def marker(suffix: str) -> None:
        observer.execute("DO $$ BEGIN RAISE LOG '" + token + suffix + "'; END $$")

    url = f"{path}{sep(path)}per_page={per_page}&page=1"
    marker("start")
    resp = client.get(url)
    resp.raise_for_status()
    payload = resp.json()["data"]
    marker("end")

    raw = subprocess.run(
        ["docker", "logs", "--tail", "3000", PG.container_name],
        check=True,
        capture_output=True,
        encoding="utf8",
        errors="replace",
    )
    combined = raw.stdout + "\n" + raw.stderr
    assert token + "start" in combined and token + "end" in combined
    segment = combined.split(token + "start")[-1].split(token + "end")[0]
    sql_verbs = re.findall(
        r"LOG:\s+(?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH|EXPLAIN|REFRESH|BEGIN|ROLLBACK)\b",
        segment,
        re.I,
    )
    files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    ordering = re.findall(r"ORDER BY [^\n]+ OFFSET \$\d+ LIMIT[^\n]*", segment)[:1]

    plan_summaries = []
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        hit = segment.find("plan:\n", pos)
        if hit == -1:
            break
        start = hit + len("plan:\n")
        while start < len(segment) and segment[start].isspace():
            start += 1
        try:
            doc, end_pos = decoder.raw_decode(segment, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        pos = end_pos
        qtext = str(doc.get("Query Text") or "")
        if "subscribers" not in qtext.lower() or "pg_stat" in qtext.lower():
            continue
        nodes = []
        pending = [doc["Plan"]]
        while pending:
            node = pending.pop()
            children = node.get("Plans") or []
            actual = float(node.get("Actual Rows", 0) or 0) * float(node.get("Actual Loops", 1) or 1)
            removed = float(node.get("Rows Removed by Filter", 0) or 0) * float(node.get("Actual Loops", 1) or 1)
            own_tw = max(0, int(node.get("Temp Written Blocks") or 0) - sum(int(c.get("Temp Written Blocks") or 0) for c in children))
            if node.get("Node Type") == "Seq Scan" or own_tw > 0 or removed >= 100:
                nodes.append(
                    {
                        "nodeType": node.get("Node Type"),
                        "relation": node.get("Relation Name"),
                        "actualRows": actual,
                        "rowsRemoved": removed,
                        "ownTempWritten": own_tw,
                    }
                )
            pending.extend(children)
        plan_summaries.append({"queryPrefix": re.sub(r"\s+", " ", qtext).strip()[:140], "nodes": nodes})

    ids = [item["id"] for item in payload["results"]]
    return {
        "returned": len(ids),
        "distinctInPage": len(set(ids)),
        "total": payload["total"],
        "page": payload["page"],
        "perPage": payload["per_page"],
        "sqlVerbs": sql_verbs,
        "sqlDataCount": sum(1 for v in sql_verbs if v.upper() in {"SELECT", "UPDATE", "INSERT", "DELETE", "WITH", "EXPLAIN", "REFRESH"}),
        "tempFileBytes": files,
        "ordering": ordering,
        "plans": plan_summaries,
    }


def sweep_pages(client: httpx.Client, path: str, per_page: int, num_pages: int, page_nums: list[int] | None = None) -> dict:
    nums = page_nums if page_nums is not None else list(range(1, num_pages + 1))
    pages = []
    first_seen: dict[int, int] = {}
    cross_pairs: list[list[int]] = []
    cross_seen: set[tuple[int, int]] = set()
    cross_ids: list[int] = []
    within_pages: list[dict] = []
    totals = set()
    echoed_pages = []
    flat_ids: list[int] = []

    for p in nums:
        data = client.get(f"{path}{sep(path)}per_page={per_page}&page={p}").raise_for_status().json()["data"]
        ids = [item["id"] for item in data["results"]]
        pages.append(ids)
        flat_ids.extend(ids)
        totals.add(data["total"])
        echoed_pages.append({"requested": p, "returnedPage": data["page"], "count": len(ids)})
        dups_here = len(ids) - len(set(ids))
        if dups_here:
            seen_here = set()
            sample = []
            for sid in ids:
                if sid in seen_here and sid not in sample:
                    sample.append(sid)
                seen_here.add(sid)
            within_pages.append({"page": p, "dupPositions": dups_here, "sampleIds": sample[:5]})
        for sid in ids:
            prev = first_seen.get(sid)
            if prev is None:
                first_seen[sid] = p
            elif prev != p:
                pair = (prev, p)
                if pair not in cross_seen:
                    cross_seen.add(pair)
                    cross_pairs.append([prev, p])
                if sid not in cross_ids:
                    cross_ids.append(sid)

    return {
        "perPage": per_page,
        "requestedPages": nums,
        "echoedPages": echoed_pages,
        "totalPositions": len(flat_ids),
        "distinctIds": len(set(flat_ids)),
        "withinPageDupPages": within_pages,
        "crossPagePairs": cross_pairs[:10],
        "crossPageDupCount": len(cross_ids),
        "crossPageSampleIds": cross_ids[:10],
        "totals": sorted(totals),
        "firstPageIds": pages[0] if pages else [],
        "flatIds": flat_ids,
    }


def sql_ground_truth(db: psycopg.Connection, name: str) -> dict:
    lids = LIST_IDS[name]
    if lids:
        distinct_total = db.execute(
            "SELECT COUNT(DISTINCT subscriber_id) FROM subscriber_lists WHERE list_id = ANY(%s::int[])",
            (lids,),
        ).fetchone()[0]
        join_total = db.execute(
            "SELECT COUNT(*) FROM subscribers s LEFT JOIN subscriber_lists sl ON sl.subscriber_id = s.id WHERE sl.list_id = ANY(%s::int[])",
            (lids,),
        ).fetchone()[0]
        order = "s.created_at DESC, s.id DESC" if "created" in name else "s.id DESC"
        distinct_ids = [
            r[0]
            for r in db.execute(
                f"SELECT DISTINCT s.id, s.created_at FROM subscribers s JOIN subscriber_lists sl ON sl.subscriber_id = s.id WHERE sl.list_id = ANY(%s::int[]) ORDER BY {order} LIMIT 200",
                (lids,),
            ).fetchall()
        ]
    else:
        distinct_total = db.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
        join_total = distinct_total
        distinct_ids = [
            r[0] for r in db.execute("SELECT id FROM subscribers ORDER BY id DESC LIMIT 200").fetchall()
        ]
    tied_newest = db.execute(
        "SELECT COUNT(*) FROM subscribers WHERE created_at = '2026-06-01T00:00:00Z'::timestamptz"
    ).fetchone()[0]
    return {
        "distinctTotal": distinct_total,
        "joinTotal": join_total,
        "overlapExtras": join_total - distinct_total,
        "tiedNewestCreatedAt": tied_newest,
        "first200DistinctIds": distinct_ids,
    }


def audit(client: httpx.Client, db: psycopg.Connection, observer: psycopg.Connection) -> dict:
    settings_rows = dict(
        db.execute(
            "SELECT key, value FROM settings WHERE key IN "
            "('smtp', 'bounce.mailboxes', 'app.check_updates', 'app.send_optin_confirmation', "
            "'bounce.enabled', 'bounce.webhooks_enabled', 'app.notify_emails', 'messengers')"
        ).fetchall()
    )
    delivery_disabled = {
        "allSmtpDisabled": all(not item.get("enabled") for item in settings_rows["smtp"]),
        "allMailboxesDisabled": all(not item.get("enabled") for item in settings_rows["bounce.mailboxes"]),
        "checkUpdates": settings_rows["app.check_updates"],
        "sendOptinConfirmation": settings_rows["app.send_optin_confirmation"],
        "bounceEnabled": settings_rows["bounce.enabled"],
        "bounceWebhooksEnabled": settings_rows["bounce.webhooks_enabled"],
        "notifyEmails": settings_rows["app.notify_emails"],
        "messengers": settings_rows["messengers"],
    }

    routes = {}
    for name, path in LISTS.items():
        gt = sql_ground_truth(db, name)
        # Warm cache/pool
        client.get(f"{path}{sep(path)}per_page=5&page=1").raise_for_status()
        traces = {str(sz): trace(client, observer, path, sz) for sz in (5, 50)}

        sweeps = {}
        for sz in (10, 50):
            s1 = sweep_pages(client, path, sz, 200 // sz)
            s2 = sweep_pages(client, path, sz, 200 // sz)
            flat1 = s1.pop("flatIds")
            flat2 = s2.pop("flatIds")
            s1["repeatIdentical"] = flat1 == flat2
            s1["matchesDistinctOrder"] = flat1 == gt["first200DistinctIds"]
            s1["matchesDistinctTotal"] = s1["totals"] == [gt["distinctTotal"]]
            s1["matchesJoinTotal"] = s1["totals"] == [gt["joinTotal"]]
            s1["firstPageIds"] = s1["firstPageIds"][:12]
            sweeps[str(sz)] = s1

        # Emulate dbcheck pagination.py offset-as-page probes (page=0,10,20 and page=0,1,2)
        p_01020 = sweep_pages(client, path, 10, 3, page_nums=[0, 10, 20])
        p_01020.pop("flatIds")
        p_01020["firstPageIds"] = p_01020["firstPageIds"][:12]
        p_012 = sweep_pages(client, path, 1, 3, page_nums=[0, 1, 2])
        p_012.pop("flatIds")

        beyond = client.get(f"{path}{sep(path)}per_page=10&page=9999").raise_for_status().json()["data"]
        gt_summary = {k: v for k, v in gt.items() if k != "first200DistinctIds"}
        routes[name] = {
            "path": path,
            "sql": gt_summary,
            "traces": traces,
            "truePageSweeps": sweeps,
            "dbcheckOffsetAsPage_10_0_10_20": p_01020,
            "dbcheckOffsetAsPage_1_0_1_2": p_012,
            "pastEnd": {
                "resultsIsNull": beyond["results"] is None,
                "returned": None if beyond["results"] is None else len(beyond["results"]),
                "total": beyond["total"],
            },
        }

    return {
        "pgVersion": VERSION,
        "deliveryDisabled": delivery_disabled,
        "rowCounts": {
            "subscribers": db.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0],
            "lists": db.execute("SELECT COUNT(*) FROM lists").fetchone()[0],
            "subscriber_lists": db.execute("SELECT COUNT(*) FROM subscriber_lists").fetchone()[0],
        },
        "routes": routes,
    }


def main() -> None:
    create_managed_db(PG, NAME, template="dbcheck_tpl_scale")
    try:
        with psycopg.connect(build_dsn(PG), autocommit=True) as observer:
            for setting in (
                "log_statement='all'",
                "log_temp_files=0",
                "log_parameter_max_length=0",
                "auto_explain.log_min_duration='0ms'",
            ):
                observer.execute(f"ALTER DATABASE {NAME} SET {setting}")
            with start_app(CFG.app, PG, NAME, APP) as server, psycopg.connect(
                build_dsn(PG, NAME), autocommit=True
            ) as db, httpx.Client(
                base_url=server.base_url, headers=HEADERS, timeout=30, trust_env=False
            ) as client:
                result = audit(client, db, observer)
            out = HERE / ".dbcheck"
            out.mkdir(exist_ok=True)
            (out / "audit.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
            print(json.dumps(result, indent=2))
    finally:
        drop_managed_db(PG, NAME)


if __name__ == "__main__":
    main()
