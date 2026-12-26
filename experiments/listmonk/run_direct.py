"""Run unchanged dbcheck S2 detector directly when dbcheck init/run crash on matview indexes."""
import asyncio
import json
import sys
from pathlib import Path

from dbcheck.config.schema import DbcheckConfig, FlowsFile
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import (
    apply_migrations,
    create_managed_db,
    drop_managed_db,
    freeze_template,
)
from dbcheck.seed.custom import run_custom_seed
from dbcheck.suites.s2_scale_explain import run_s2_scale_explain
from prepare import APP, HERE


def build_templates(pg, cfg: DbcheckConfig) -> int:
    tpl_empty = "dbcheck_tpl_empty"
    tpl_scale = "dbcheck_tpl_scale"
    drop_managed_db(pg, tpl_empty)
    create_managed_db(pg, tpl_empty, role="tpl_empty")
    apply_migrations(
        pg,
        tpl_empty,
        APP,
        sql_dir=cfg.migrations.sql_dir,
        command=cfg.migrations.command,
        timeout_ms=cfg.migrations.timeout_ms,
    )
    freeze_template(pg, tpl_empty)

    drop_managed_db(pg, tpl_scale)
    create_managed_db(pg, tpl_scale, role="tpl_scale", template=tpl_empty)
    total_rows = run_custom_seed(
        pg,
        tpl_scale,
        APP,
        cfg.seed.custom_seed_command,
        "scale",
        cfg.seed.scale_rows_per_root_table,
        cfg.seed.prng_seed,
    )
    freeze_template(pg, tpl_scale)
    return total_rows


def run_s2_flows() -> dict:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf8"))
    flows_file = FlowsFile.model_validate_json((APP / "dbcheck.flows.json").read_text(encoding="utf8"))
    pg, pg_version = ensure_postgres(cfg.postgres)

    total_rows = 0
    if "--reuse-template" not in sys.argv[1:]:
        total_rows = build_templates(pg, cfg)

    tmp_db = "dbcheck_tmp_s2_direct"
    drop_managed_db(pg, tmp_db)
    create_managed_db(pg, tmp_db, role="s2", template="dbcheck_tpl_scale")
    dsn = build_dsn(pg, tmp_db)

    results = []
    try:
        with start_app(cfg.app, pg, tmp_db, APP) as app_proc:
            for flow in flows_file.flows:
                called: list[tuple[str, str]] = []
                try:
                    findings, metrics = asyncio.run(
                        run_s2_scale_explain(
                            app_proc.base_url,
                            dsn,
                            pg,
                            tmp_db,
                            [flow],
                            cfg.thresholds,
                            called,
                        )
                    )
                    # Strip any headers or secrets (already absent from Finding/EndpointMetric).
                    results.append(
                        {
                            "flowId": flow.id,
                            "mode": flow.steps[0].attack.mode,
                            "endpoint": f"{flow.steps[0].method} {flow.steps[0].path}",
                            "calledCount": len(called),
                            "calledPaths": [p for _, p in called],
                            "error": None,
                            "findings": [f.model_dump(mode="json") for f in findings],
                            "metrics": {k: v.model_dump(mode="json", by_alias=True) for k, v in metrics.items()},
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "flowId": flow.id,
                            "mode": flow.steps[0].attack.mode,
                            "endpoint": f"{flow.steps[0].method} {flow.steps[0].path}",
                            "calledCount": len(called),
                            "calledPaths": [p for _, p in called],
                            "error": f"{type(exc).__name__}: {exc}",
                            "findings": [],
                            "metrics": {},
                        }
                    )
            app_logs = app_proc.recent_logs(40)
    finally:
        drop_managed_db(pg, tmp_db)

    payload = {
        "pgVersion": pg_version,
        "port": pg.port,
        "containerName": pg.container_name,
        "scaleRows": total_rows,
        "results": results,
        "appStartupLogTail": app_logs,
    }
    out = HERE / ".dbcheck"
    out.mkdir(exist_ok=True)
    (out / "s2_direct.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf8")
    return payload


if __name__ == "__main__":
    data = run_s2_flows()
    print(json.dumps(data, indent=2))
