"""Check live API responses against plain SQL on a separate clone. No suite code."""
import concurrent.futures
import json
from pathlib import Path
import re
import subprocess
import uuid

import httpx
import psycopg
from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db
from prepare import APP, HERE, LISTS, STAR

NAME = "dbcheck_tmp_miniflux_audit"
CFG = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text())
HEADERS = json.loads((APP / "dbcheck.flows.json").read_text())["flows"][0]["steps"][0]["headers"]
PG, VERSION = ensure_postgres(CFG.postgres)


def trace(client, observer, path, size=None):
    # Server statement and temp-file logs, independent of dbcheck's counters.
    token = uuid.uuid4().hex
    def marker(suffix):
        observer.execute("DO $$ BEGIN RAISE LOG '" + token + suffix + "'; END $$")
    marker("start")
    if size is None:
        assert client.put(path).status_code == 204
    else:
        data = client.get(path + f"&limit={size}").raise_for_status().json()
    marker("end")
    raw = subprocess.run(["docker", "logs", "--tail", "1500", PG.container_name],
                         check=True, capture_output=True, encoding="utf8", errors="replace")
    assert token + "start" in raw.stderr and token + "end" in raw.stderr
    segment = raw.stderr.split(token + "start")[-1].split(token + "end")[0]
    sql = re.findall(r"LOG:  (?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
                     segment, re.I)
    files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    assert sql, "No SQL in server log"
    if size is None:
        return sql
    nodes = []
    for match in re.finditer(r"plan:\s*", segment):
        plan = json.JSONDecoder().raw_decode(segment, match.end())[0]
        if "count(*) OVER()" not in plan.get("Query Text", ""):
            continue
        pending = [plan["Plan"]]
        while pending:
            node = pending.pop()
            children = node.get("Plans", [])
            writes = node.get("Temp Written Blocks", 0)
            child_writes = sum(c.get("Temp Written Blocks", 0) for c in children)
            if writes or node["Node Type"] == "WindowAgg":
                nodes.append([node["Node Type"], writes, child_writes])
            pending.extend(children)
    return {"returned": len(data["entries"]), "total": data["total"], "statements": sql,
            "tempFileBytes": files, "planNodeWrites": nodes,
            "ordering": re.findall(r'ORDER BY [^\n]+ LIMIT \d+', segment)[:1]}


def audit(client, db, observer):
    results = {}
    for name, path in LISTS.items():
        condition = {"all": "", "unread": " AND status='unread'", "feed": " AND feed_id=1"}[name]
        expected = [row[0] for row in db.execute(
            "SELECT id FROM entries WHERE user_id=1" + condition + " ORDER BY published_at DESC, id DESC")]
        client.get(path + "&limit=5").raise_for_status()
        checks = {size: trace(client, observer, path, size) for size in (5, 50)}
        pages = []
        for size in (10, 50):
            ids = []
            totals = set()
            for offset in range(0, 200, size):
                data = client.get(path + f"&limit={size}&offset={offset}").raise_for_status().json()
                totals.add(data["total"])
                ids.extend(item["id"] for item in data["entries"])
            pages.append({"size": size, "returned": len(ids), "distinct": len(set(ids)),
                          "exactOrder": ids == expected[:200], "correctTotals": totals == {len(expected)}})
        beyond = client.get(path + f"&limit=10&offset={len(expected)}").raise_for_status().json()
        results[name] = {"queries": checks, "pages": pages, "expectedTotal": len(expected),
                         "emptyPageCorrect": beyond["entries"] == [] and beyond["total"] == len(expected)}
    def state():
        return db.execute("SELECT starred FROM entries WHERE id=1 AND user_id=1").fetchone()[0]
    before = state()
    writes = trace(client, observer, STAR)
    flipped = state()
    client.put(STAR).raise_for_status()
    assert state() == before and flipped != before
    successes = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(10):
            responses = list(pool.map(client.put, [STAR, STAR]))
            successes += int(all(r.status_code == 204 for r in responses) and state() == before)
    results["toggle"] = {"singleChanged": flipped != before, "pairsPassed": successes, "pairs": 10,
                         "statements": writes}
    return results


create_managed_db(PG, NAME, template="dbcheck_tpl_scale")
try:
    with psycopg.connect(build_dsn(PG), autocommit=True) as observer:
        for setting in ("log_statement='all'", "log_temp_files=0", "log_parameter_max_length=0",
                        "auto_explain.log_min_duration='0ms'"):
            observer.execute(f"ALTER DATABASE {NAME} SET {setting}")
        with start_app(CFG.app, PG, NAME, APP) as server, psycopg.connect(
            build_dsn(PG, NAME), autocommit=True
        ) as db, httpx.Client(base_url=server.base_url, headers=HEADERS,
                               timeout=30, trust_env=False) as client:
            result = audit(client, db, observer)
            result["work_mem"] = db.execute("SHOW work_mem").fetchone()[0]
        # Change only the clone's default. A fresh app pool picks up the new setting.
        observer.execute(f"ALTER DATABASE {NAME} SET work_mem='64MB'")
        with start_app(CFG.app, PG, NAME, APP) as server, httpx.Client(
            base_url=server.base_url, headers=HEADERS, timeout=30, trust_env=False
        ) as client:
            result["control64MB"] = {name: trace(client, observer, path, 50)
                                    for name, path in LISTS.items()}
        out = HERE / ".dbcheck"
        out.mkdir(exist_ok=True)
        (out / "audit.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result))
finally:
    drop_managed_db(PG, NAME)
