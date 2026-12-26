"""Typer CLI entry point: init | run | verify | diff | clean."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import typer

from dbcheck.config.detect import detect_repo
from dbcheck.config.schema import (
    AppConfig,
    DbcheckConfig,
    EndpointMetric,
    Finding,
    FlowsFile,
    MigrationsConfig,
    RunReport,
)
from dbcheck.introspect.coverage import compute_coverage
from dbcheck.introspect.init_brief import render_init_brief
from dbcheck.introspect.pg_catalog import (
    SchemaInfo,
    diff_table_stats,
    introspect_schema,
    snapshot_table_stats,
)
from dbcheck.introspect.routes import discover_routes
from dbcheck.report.diff import diff_reports
from dbcheck.report.packet import format_output
from dbcheck.report.store import get_git_sha, load_run_report, make_run_id, save_run_report
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres, remove_container
from dbcheck.runtime.template_db import (
    apply_migrations,
    cleanup_managed_dbs,
    create_managed_db,
    drop_managed_db,
    freeze_template,
)
from dbcheck.seed.boundary_gen import seed_boundary_db
from dbcheck.seed.custom import run_custom_seed
from dbcheck.seed.scale_gen import seed_scale_db
from dbcheck.suites.flow_executor import snapshot_pg_stat_statements, startup_probe
from dbcheck.suites.s1_concurrency import run_s1_concurrency
from dbcheck.suites.s2_scale_explain import run_s2_scale_explain
from dbcheck.suites.s3_pool_locks import run_s3_pool_locks
from dbcheck.suites.s4_boundary_cascade import run_s4_boundary_cascade

app = typer.Typer(
    add_completion=False, pretty_exceptions_show_locals=False,
    help="PostgreSQL 16 stress and regression verifier.",
)


def _load_config(repo_root: Path) -> DbcheckConfig:
    cfg_path = repo_root / "dbcheck.config.json"
    if not cfg_path.is_file():
        raise typer.BadParameter(f"Missing {cfg_path}. Run `dbcheck init --repo {repo_root}` first.")
    return DbcheckConfig.model_validate_json(cfg_path.read_text(encoding="utf-8"))


def _load_flows(repo_root: Path) -> FlowsFile:
    flows_path = repo_root / "dbcheck.flows.json"
    if not flows_path.is_file():
        raise typer.BadParameter(f"Missing {flows_path}. Create it from dbcheck.init.md first.")
    return FlowsFile.model_validate_json(flows_path.read_text(encoding="utf-8"))


def _build_templates(
    pg_cfg,
    cfg: DbcheckConfig,
    repo_root: Path,
    scale_rows: int,
    need_boundary: bool,
    need_scale: bool,
) -> tuple[SchemaInfo, int, float, list[str]]:
    tpl_empty = "dbcheck_tpl_empty"
    tpl_boundary = "dbcheck_tpl_boundary"
    tpl_scale = "dbcheck_tpl_scale"
    warnings: list[str] = []

    drop_managed_db(pg_cfg, tpl_empty)
    create_managed_db(pg_cfg, tpl_empty, role="tpl_empty")
    apply_migrations(
        pg_cfg,
        tpl_empty,
        repo_root,
        sql_dir=cfg.migrations.sql_dir,
        command=cfg.migrations.command,
        timeout_ms=cfg.migrations.timeout_ms,
    )
    schema = introspect_schema(build_dsn(pg_cfg, tpl_empty))
    freeze_template(pg_cfg, tpl_empty)

    command = cfg.seed.custom_seed_command
    if need_boundary:
        drop_managed_db(pg_cfg, tpl_boundary)
        create_managed_db(pg_cfg, tpl_boundary, role="tpl_boundary", template=tpl_empty)
        if command:
            run_custom_seed(pg_cfg, tpl_boundary, repo_root, command, "boundary", scale_rows, cfg.seed.prng_seed)
        else:
            warnings.extend(seed_boundary_db(build_dsn(pg_cfg, tpl_boundary), schema))
        freeze_template(pg_cfg, tpl_boundary)

    total_scale_rows = 0
    seed_scale_ms = 0.0
    if need_scale:
        drop_managed_db(pg_cfg, tpl_scale)
        create_managed_db(pg_cfg, tpl_scale, role="tpl_scale", template=tpl_empty)
        if command:
            started = time.perf_counter()
            total_scale_rows = run_custom_seed(
                pg_cfg, tpl_scale, repo_root, command, "scale", scale_rows, cfg.seed.prng_seed
            )
            seed_scale_ms = (time.perf_counter() - started) * 1000
        else:
            total_scale_rows, seed_scale_ms, sw = seed_scale_db(
                build_dsn(pg_cfg, tpl_scale),
                schema,
                rows_per_root=scale_rows,
                zipf_skew=cfg.seed.zipf_skew,
                prng_seed=cfg.seed.prng_seed,
            )
            warnings.extend(sw)
        freeze_template(pg_cfg, tpl_scale)

    return schema, total_scale_rows, seed_scale_ms, warnings


@app.command()
def init(
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository path."),
) -> None:
    """Boot disposable PG 16, apply migrations, inspect pg_catalog, emit config and init brief."""
    repo_root = repo.resolve()
    cfg_path = repo_root / "dbcheck.config.json"

    if cfg_path.is_file():
        cfg = _load_config(repo_root)
    else:
        detected = detect_repo(repo_root)
        cfg = DbcheckConfig(
            migrations=MigrationsConfig(
                sqlDir=detected.sql_dir,
                command=detected.migration_command,
            ),
            app=AppConfig(
                startCommand=detected.start_command,
                healthPath=detected.health_path,
            ),
        )
        cfg_path.write_text(cfg.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8")

    pg_cfg, _ = ensure_postgres(cfg.postgres)
    tmp_db = "dbcheck_tmp_init"
    try:
        drop_managed_db(pg_cfg, tmp_db)
        create_managed_db(pg_cfg, tmp_db, role="init")
        apply_migrations(
            pg_cfg,
            tmp_db,
            repo_root,
            sql_dir=cfg.migrations.sql_dir,
            command=cfg.migrations.command,
            timeout_ms=cfg.migrations.timeout_ms,
        )
        schema = introspect_schema(build_dsn(pg_cfg, tmp_db))
        routes = discover_routes(
            repo_root,
            openapi_file=cfg.app.openapi_file,
            openapi_url=cfg.app.openapi_url,
        )
        brief = render_init_brief(schema, routes)
        brief_path = repo_root / "dbcheck.init.md"
        brief_path.write_text(brief, encoding="utf-8")
        typer.echo(
            f"Initialized: {cfg_path.name}, {brief_path.name} "
            f"(schemaHash={schema.schema_hash}, tables={len(schema.tables)}, routes={len(routes)})"
        )
    finally:
        drop_managed_db(pg_cfg, tmp_db)


def _execute_suites(
    repo_root: Path,
    cfg: DbcheckConfig,
    flows_file: FlowsFile,
    requested_suites: set[str],
    scale_rows: int,
    target_finding_id: str | None = None,
) -> tuple[RunReport, Path | None]:
    selected_modes = {
        "s1": {"same_key_burst", "deadlock_pair"},
        "s2": {"dual_limit", "explain_probe", "pagination"},
        "s3": {"pool_leak"},
        "s4": {"boundary", "cascade_delete"},
    }
    attacks = [(flow, step.attack.mode) for flow in flows_file.flows for step in flow.steps
               if step.attack]
    modes = {mode for _, mode in attacks}
    requested_suites = {key for key in requested_suites if selected_modes[key] & modes}
    if not requested_suites:
        raise typer.BadParameter("No matching checks in dbcheck.flows.json")
    for flow, mode in attacks:
        if "s1" in requested_suites and mode == "same_key_burst" and not flow.invariants:
            raise typer.BadParameter(f"{flow.id} needs an invariant to check lost updates")
    t_start = time.perf_counter()
    pg_cfg, pg_version = ensure_postgres(cfg.postgres)

    need_boundary = "s4" in requested_suites
    need_scale = bool(requested_suites & {"s1", "s2", "s3"})
    schema, total_scale_rows, seed_scale_ms, warnings = _build_templates(
        pg_cfg,
        cfg,
        repo_root,
        scale_rows=scale_rows,
        need_boundary=need_boundary,
        need_scale=need_scale,
    )

    if flows_file.schema_hash != schema.schema_hash:
        warnings.append(
            f"Schema drift detected: flows={flows_file.schema_hash[:18]} vs live={schema.schema_hash[:18]}"
        )

    findings: list[Finding] = []
    all_metrics: dict[str, EndpointMetric] = {}
    probes: list[dict] = []
    called_endpoints: list[tuple[str, str]] = []
    combined_table_deltas: dict[str, dict[str, int]] = {}
    clone_times: list[float] = []

    def _merge_deltas(new_delta: dict[str, dict[str, int]]) -> None:
        for tbl, vals in new_delta.items():
            cur = combined_table_deltas.setdefault(tbl, {})
            for k, v in vals.items():
                cur[k] = cur.get(k, 0) + v

    # Run S1, S2, S3 each on its own clean template_scale clone so runs never pollute each other.
    for suite_key, tpl_name in (("s2", "dbcheck_tpl_scale"), ("s1", "dbcheck_tpl_scale"), ("s3", "dbcheck_tpl_scale"), ("s4", "dbcheck_tpl_boundary")):
        if suite_key not in requested_suites:
            continue
        tmp_db = f"dbcheck_tmp_{suite_key}"
        drop_managed_db(pg_cfg, tmp_db)
        clone_ms = create_managed_db(pg_cfg, tmp_db, role=suite_key, template=tpl_name)
        clone_times.append(clone_ms)
        dsn = build_dsn(pg_cfg, tmp_db)
        try:
            before_boot = snapshot_pg_stat_statements(dsn)
            with start_app(cfg.app, pg_cfg, tmp_db, repo_root) as app_proc:
                probes.append(startup_probe(suite_key, before_boot, snapshot_pg_stat_statements(dsn)))
                before_stats = snapshot_table_stats(dsn)
                if suite_key == "s1":
                    f_list, met = asyncio.run(
                        run_s1_concurrency(
                            app_proc.base_url,
                            dsn,
                            flows_file.flows,
                            called_endpoints,
                            target_finding_id=target_finding_id,
                            pg_cfg=pg_cfg,
                            probes=probes,
                        )
                    )
                    findings.extend(f_list)
                    all_metrics.update(met)
                elif suite_key == "s2":
                    f_list, met = asyncio.run(
                        run_s2_scale_explain(
                            app_proc.base_url,
                            dsn,
                            pg_cfg,
                            tmp_db,
                            flows_file.flows,
                            cfg.thresholds,
                            called_endpoints,
                            target_finding_id=target_finding_id,
                            probes=probes,
                        )
                    )
                    findings.extend(f_list)
                    all_metrics.update(met)
                elif suite_key == "s3":
                    f_list = asyncio.run(
                        run_s3_pool_locks(
                            app_proc.base_url,
                            dsn,
                            tmp_db,
                            flows_file.flows,
                            cfg.thresholds,
                            called_endpoints,
                            target_finding_id=target_finding_id,
                        )
                    )
                    findings.extend(f_list)
                elif suite_key == "s4":
                    f_list = asyncio.run(
                        run_s4_boundary_cascade(
                            app_proc.base_url,
                            dsn,
                            flows_file.flows,
                            cfg.thresholds,
                            called_endpoints,
                            target_finding_id=target_finding_id,
                        )
                    )
                    findings.extend(f_list)
                after_stats = snapshot_table_stats(dsn)
                _merge_deltas(diff_table_stats(before_stats, after_stats))
        finally:
            drop_managed_db(pg_cfg, tmp_db)

    routes = discover_routes(repo_root)
    coverage = compute_coverage(schema, routes, combined_table_deltas, called_endpoints)
    git_sha = get_git_sha(repo_root)
    run_id = make_run_id(git_sha)
    duration_ms = int((time.perf_counter() - t_start) * 1000.0)

    confirmed_bugs = sum(1 for f in findings if f.status == "CONFIRMED")
    flaky = sum(1 for f in findings if f.status == "FLAKY_RACE")

    report = RunReport(
        runId=run_id,
        gitSha=git_sha,
        schemaHash=schema.schema_hash,
        pgVersion=pg_version,
        scaleRows=total_scale_rows,
        durationMs=duration_ms,
        templateCloneMs=round(sum(clone_times) / len(clone_times), 2) if clone_times else None,
        seedScaleMs=round(seed_scale_ms, 2) if need_scale else None,
        coverage=coverage,
        summary={"bugs": confirmed_bugs, "flaky": flaky, "regressions": 0},
        metrics=all_metrics,
        probes=probes,
        findings=findings,
        regressions=[],
        warnings=warnings,
    )
    return report, None


_MODES = {
    "lost_update": {"same_key_burst"},
    "invariant_violation": {"same_key_burst"},
    "deadlock_40p01": {"deadlock_pair"},
    "n_plus_one": {"dual_limit"},
    "pagination_overlap": {"pagination"},
    "pagination_mismatch": {"pagination"},
    "total_mismatch": {"pagination"},
    "high_filter_rejection": {"dual_limit", "explain_probe"},
    "seq_scan_missing_index": {"dual_limit", "explain_probe"},
    "temp_disk_spill": {"dual_limit", "explain_probe"},
    "idle_in_tx_leak": {"pool_leak"},
    "lock_wait_spike": {"pool_leak"},
    "boundary_500": {"boundary"},
    "cascade_wipe": {"cascade_delete"},
}


def _parse_suites(value: str) -> set[str]:
    requested = {part.strip().lower() for part in value.split(",") if part.strip()}
    if not requested or requested - {"s1", "s2", "s3", "s4"}:
        raise typer.BadParameter("Select one or more of s1,s2,s3,s4", param_hint="--suites")
    return requested


def _previous_finding(root: Path, finding_id: str) -> Finding:
    runs = sorted((root / ".dbcheck" / "runs").glob("*.json"),
                  key=lambda path: path.stat().st_mtime_ns, reverse=True)
    for path in [*runs, root / "dbcheck-baseline.json"]:
        if path.is_file():
            for finding in load_run_report(path).findings:
                if finding.id == finding_id:
                    return finding
    raise typer.BadParameter("No matching finding in local runs or baseline", param_hint="--id")


@app.command()
def run(
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository path."),
    suites: str = typer.Option("s1,s2,s3,s4", "--suites", help="Comma-separated suites to execute."),
    scale: int | None = typer.Option(None, "--scale", help="Rows per root table for scale DB."),
    as_json: bool = typer.Option(False, "--json", help="Emit compact JSON packet."),
    save_baseline: bool = typer.Option(False, "--save-baseline", help="Save run as dbcheck-baseline.json."),
) -> None:
    """Seed templates, clone DBs, run Suites S1-S4, save archive, diff baseline, emit packet."""
    repo_root = repo.resolve()
    cfg = _load_config(repo_root)
    flows_file = _load_flows(repo_root)
    requested = _parse_suites(suites)
    scale_rows = scale if scale is not None else cfg.seed.scale_rows_per_root_table

    report, _ = _execute_suites(repo_root, cfg, flows_file, requested, scale_rows)

    baseline_path = repo_root / "dbcheck-baseline.json"
    if baseline_path.is_file() and not save_baseline:
        base = load_run_report(baseline_path)
        regs = diff_reports(base, report, cfg.thresholds)
        report.regressions = regs
        report.summary["regressions"] = len(regs)

    out_path = save_run_report(repo_root, report, save_baseline=save_baseline)
    typer.echo(format_output(report, out_path, as_json=as_json))
    if report.findings or report.regressions:
        raise typer.Exit(code=1)
    if report.inconclusive:
        raise typer.Exit(code=2)


@app.command()
def verify(
    finding_id: str = typer.Option(..., "--id", help="Finding ID to re-verify."),
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository path."),
    suites: str = typer.Option("s1,s2,s3,s4", "--suites", help="Suite(s) containing the finding."),
    scale: int | None = typer.Option(None, "--scale", help="Rows per root table."),
) -> None:
    """Re-run only the targeted finding and print compact PASS/FAIL."""
    repo_root = repo.resolve()
    cfg = _load_config(repo_root)
    flows_file = _load_flows(repo_root)
    requested = _parse_suites(suites)
    scale_rows = scale if scale is not None else cfg.seed.scale_rows_per_root_table

    original = _previous_finding(repo_root, finding_id)
    suite = original.suite.split("_", 1)[0]
    if suite not in requested:
        raise typer.BadParameter(f"Finding requires {suite}", param_hint="--suites")
    matches = [
        flow for flow in flows_file.flows if flow.id == original.flow_id
        and any(
            step.attack
            and step.attack.mode in _MODES.get(original.finding_class, set())
            and f"{step.method} {step.path}" == original.endpoint
            and (
                original.finding_class not in {"lost_update", "invariant_violation"}
                or step.attack.invariant_class == original.finding_class
            )
            for step in flow.steps
        )
    ]
    if len(matches) != 1 or (original.finding_class in {"lost_update", "invariant_violation"} and not matches[0].invariants):
        raise typer.BadParameter("Original check missing or ambiguous in dbcheck.flows.json")
    report, _ = _execute_suites(
        repo_root, cfg, flows_file.model_copy(update={"flows": matches}), {suite}, scale_rows
    )
    if report.inconclusive:
        raise typer.BadParameter(report.inconclusive[0]["inconclusive"])
    # A rewrite can change the SQL fingerprint while leaving the same problem.
    hit = next((f for f in report.findings if f.id == finding_id), None)
    if hit is None:
        hit = next((f for f in report.findings if f.endpoint == original.endpoint
                    and f.finding_class == original.finding_class), None)
    if original.finding_class in {"seq_scan_missing_index", "temp_disk_spill", "high_filter_rejection"} and not hit:
        metric = report.metrics.get(original.endpoint)
        if not metric or not metric.top_plan_node:
            raise typer.BadParameter("Cannot verify without a captured query plan")
    if original.finding_class in {"lost_update", "invariant_violation"} and not hit:
        if not any(
            p.get("mode") == "same_key_burst" and p.get("flow") == original.flow_id
            for p in report.probes
        ):
            raise typer.BadParameter("Cannot verify without executing burst probe")
    if hit is None:
        typer.echo(json.dumps({"status": "PASS", "id": finding_id}))
        return
    typer.echo(
        json.dumps(
            {
                "status": "FAIL",
                "id": hit.id,
                "evidence": hit.evidence,
            }
        )
    )
    raise typer.Exit(code=1)


@app.command()
def diff(
    base: Path = typer.Option(Path("dbcheck-baseline.json"), "--base", help="Baseline JSON report."),
    head: Path = typer.Option(..., "--head", help="Head JSON report."),
) -> None:
    """Compare two archived RunReport JSON files offline without booting PostgreSQL."""
    base_rep = load_run_report(base)
    head_rep = load_run_report(head)
    regs = diff_reports(base_rep, head_rep)
    if not regs:
        typer.echo("PASS: 0 regressions")
        return
    typer.echo(json.dumps({"status": "FAIL", "regressions": regs}, indent=2))
    raise typer.Exit(code=1)


@app.command()
def clean(
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository path."),
    remove_docker: bool = typer.Option(False, "--remove-container", help="Remove managed PG container."),
) -> None:
    """Drop managed dbcheck_tmp_* and dbcheck_tpl_* DBs (and optionally stop container)."""
    repo_root = repo.resolve()
    cfg = _load_config(repo_root) if (repo_root / "dbcheck.config.json").is_file() else DbcheckConfig(
        app=AppConfig(startCommand="noop")
    )
    if remove_docker:
        removed = remove_container(cfg.postgres.container_name)
        typer.echo(f"Removed container {cfg.postgres.container_name}: {removed}")
        return
    pg_cfg, _ = ensure_postgres(cfg.postgres)
    dropped = cleanup_managed_dbs(pg_cfg, include_templates=True)
    typer.echo(f"Dropped {len(dropped)} managed database(s): {', '.join(dropped) or 'none'}")


if __name__ == "__main__":
    app()
