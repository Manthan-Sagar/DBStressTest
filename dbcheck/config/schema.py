"""Configuration, flow specification, and report models (Pydantic v2)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PostgresConfig(BaseModel):
    mode: Literal["docker", "existing"] = "docker"
    image: str = "postgres:16-alpine"
    container_name: str = Field(default="dbcheck-pg16", alias="containerName")
    host: str = "127.0.0.1"
    port: int = 55432
    user: str = "dbcheck"
    password: str = "dbcheck_local_only"
    extensions: list[str] = Field(default_factory=lambda: ["pg_stat_statements"])
    log_file: str | None = Field(default=None, alias="logFile")
    allow_remote_disposable: bool = Field(default=False, alias="allowRemoteDisposable")

    model_config = ConfigDict(populate_by_name=True)


class MigrationsConfig(BaseModel):
    command: str | None = None
    sql_dir: str | None = Field(default=None, alias="sqlDir")
    timeout_ms: int = Field(default=30000, alias="timeoutMs")

    model_config = ConfigDict(populate_by_name=True)


class AppConfig(BaseModel):
    start_command: str = Field(alias="startCommand")
    health_path: str = Field(default="/health", alias="healthPath")
    startup_timeout_ms: int = Field(default=15000, alias="startupTimeoutMs")
    openapi_file: str | None = Field(default=None, alias="openapiFile")
    openapi_url: str | None = Field(default=None, alias="openapiUrl")
    env: dict[str, str] = Field(default_factory=dict)

    model_config = ConfigDict(populate_by_name=True)


class SeedConfig(BaseModel):
    scale_rows_per_root_table: int = Field(default=2000, alias="scaleRowsPerRootTable")
    zipf_skew: float = Field(default=1.2, alias="zipfSkew")
    prng_seed: int = Field(default=42, alias="prngSeed")
    custom_seed_command: str | None = Field(default=None, alias="customSeedCommand")

    model_config = ConfigDict(populate_by_name=True)


class ThresholdsConfig(BaseModel):
    n_plus_one_slope: float = Field(default=0.5, alias="nPlusOneSlope")
    seq_scan_min_rows: int = Field(default=5000, alias="seqScanMinRows")
    rows_removed_ratio: float = Field(default=0.85, alias="rowsRemovedRatio")
    idle_in_tx_max_ms: int = Field(default=1000, alias="idleInTxMaxMs")
    lock_wait_max_ms: int = Field(default=500, alias="lockWaitMaxMs")
    cascade_wipe_max_rows: int = Field(default=20, alias="cascadeWipeMaxRows")
    p95_regression_pct: float = Field(default=30.0, alias="p95RegressionPct")
    p95_min_abs_delta_ms: float = Field(default=15.0, alias="p95MinAbsDeltaMs")

    model_config = ConfigDict(populate_by_name=True)


class DbcheckConfig(BaseModel):
    engine: Literal["postgres"] = "postgres"
    postgres: PostgresConfig = Field(default_factory=PostgresConfig)
    migrations: MigrationsConfig = Field(default_factory=MigrationsConfig)
    app: AppConfig
    seed: SeedConfig = Field(default_factory=SeedConfig)
    thresholds: ThresholdsConfig = Field(default_factory=ThresholdsConfig)

    model_config = ConfigDict(populate_by_name=True)


class AttackSpec(BaseModel):
    mode: Literal[
        "same_key_burst",
        "deadlock_pair",
        "dual_limit",
        "pagination",
        "explain_probe",
        "boundary",
        "cascade_delete",
        "pool_leak",
    ]
    concurrency: int = Field(default=20, ge=2)
    invariant_class: Literal["lost_update", "invariant_violation"] = Field(default="lost_update", alias="invariantClass")
    timeout_ms: int = Field(default=15000, alias="timeoutMs", ge=1, le=600000)
    worker_vars: list[dict[str, Any]] = Field(default_factory=list, alias="workerVars")
    trials: int = Field(default=10, ge=1)
    small_limit: int = Field(default=5, alias="smallLimit")
    large_limit: int = Field(default=50, alias="largeLimit")
    limit_param: str = Field(default="limit", alias="limitParam")
    limit_body_path: str | None = Field(default=None, alias="limitBodyPath", min_length=1)
    cursor_param: str | None = Field(default=None, alias="cursorParam", min_length=1)
    cursor_body_path: str | None = Field(default=None, alias="cursorBodyPath", min_length=1)
    cursor_path: str | None = Field(default=None, alias="cursorPath", min_length=1)
    page_param: str | None = Field(default=None, alias="pageParam", min_length=1)
    page_body_path: str | None = Field(default=None, alias="pageBodyPath", min_length=1)
    page_start: int = Field(default=1, alias="pageStart", strict=True, ge=0, le=1)
    unique_ids: bool = Field(default=False, alias="uniqueIds", strict=True)
    total_path: str | None = Field(default=None, alias="totalPath", min_length=1)
    total_sql: str | None = Field(default=None, alias="totalSql", min_length=1)
    expected_ids_sql: str | None = Field(default=None, alias="expectedIdsSql", min_length=1)
    offset_param: str = Field(default="offset", alias="offsetParam", min_length=1)
    results_path: str = Field(default="results", alias="resultsPath", min_length=1)
    identity: str = Field(default="id", min_length=1)
    page_size: int = Field(default=10, alias="pageSize", strict=True, ge=1, le=1000)
    max_pages: int = Field(default=3, alias="maxPages", strict=True, ge=2, le=100)
    boundary_fields: list[str] = Field(default_factory=list, alias="boundaryFields")
    pair_body_a: dict[str, Any] | None = Field(default=None, alias="pairBodyA")
    pair_body_b: dict[str, Any] | None = Field(default=None, alias="pairBodyB")
    hold_ms: int = Field(default=1500, alias="holdMs")
    repeat: int = 3

    @property
    def position_param(self) -> str:
        if self.cursor_param or self.cursor_body_path:
            return "page"
        return self.page_param or self.page_body_path or self.offset_param

    def position(self, page_index: int) -> int:
        if self.cursor_param or self.cursor_body_path:
            return 1 + page_index
        return self.page_start + page_index if (self.page_param or self.page_body_path) else page_index * self.page_size

    model_config = ConfigDict(populate_by_name=True)


class FlowStep(BaseModel):
    id: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(pattern=r"^/([^/\\]|$)")
    headers: dict[str, str] = Field(default_factory=dict)
    body: dict[str, Any] | None = None
    expect_status: list[int] = Field(default_factory=lambda: [200], alias="expectStatus")
    extract: dict[str, str] = Field(default_factory=dict)
    attack: AttackSpec | None = None
    setup_sql: str | None = Field(default=None, alias="setupSql")
    wait_for_sql: str | None = Field(default=None, alias="waitForSql")

    model_config = ConfigDict(populate_by_name=True)


class InvariantSpec(BaseModel):
    id: str
    sql: str
    params: list[Any] = Field(default_factory=list)
    expect: Any = 0


class FlowSpec(BaseModel):
    id: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    template: Literal["empty", "boundary", "scale"] = "scale"
    steps: list[FlowStep]
    invariants: list[InvariantSpec] = Field(default_factory=list)


class FlowsFile(BaseModel):
    schema_hash: str = Field(alias="schemaHash")
    flows: list[FlowSpec]

    model_config = ConfigDict(populate_by_name=True)


class Finding(BaseModel):
    id: str
    finding_class: str
    suite: str
    severity: Literal["high", "medium", "low"] = "high"
    endpoint: str
    trigger: str
    invariant: str | None = None
    evidence: str
    hot_sql: str | None = None
    plan_node: dict[str, Any] | None = None
    repro_confirm: str | None = None
    status: Literal["CONFIRMED", "FLAKY_RACE", "REGRESSION"] = "CONFIRMED"
    minimal_concurrency: int | None = None
    flow_id: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


class EndpointMetric(BaseModel):
    p50_ms: float = Field(alias="p50Ms")
    p95_ms: float = Field(alias="p95Ms")
    p99_ms: float = Field(alias="p99Ms")
    queries: int | None = None
    shared_blocks: int | None = Field(default=None, alias="sharedBlocks")
    temp_written_blocks: int | None = Field(default=None, alias="tempWrittenBlocks")
    top_plan_node: str | None = Field(default=None, alias="topPlanNode")
    rows_removed_ratio: float | None = Field(default=None, alias="rowsRemovedRatio")

    model_config = ConfigDict(populate_by_name=True)


class CoverageReport(BaseModel):
    tables_hit: int = Field(alias="tablesHit")
    tables_total: int = Field(alias="tablesTotal")
    untested_tables: list[str] = Field(default_factory=list, alias="untestedTables")
    routes_hit: int = Field(alias="routesHit")
    routes_total: int = Field(alias="routesTotal")
    untested_routes: list[str] = Field(default_factory=list, alias="untestedRoutes")

    model_config = ConfigDict(populate_by_name=True)


class RunReport(BaseModel):
    run_id: str = Field(alias="runId")
    git_sha: str = Field(alias="gitSha")
    schema_hash: str = Field(alias="schemaHash")
    pg_version: str = Field(alias="pgVersion")
    scale_rows: int = Field(alias="scaleRows")
    duration_ms: int = Field(alias="durationMs")
    template_clone_ms: float | None = Field(default=None, alias="templateCloneMs")
    seed_scale_ms: float | None = Field(default=None, alias="seedScaleMs")
    coverage: CoverageReport
    summary: dict[str, int]
    metrics: dict[str, EndpointMetric] = Field(default_factory=dict)
    probes: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def inconclusive(self) -> list[dict[str, Any]]:
        return [probe for probe in self.probes if probe.get("inconclusive")]

    findings: list[Finding] = Field(default_factory=list)
    regressions: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)
