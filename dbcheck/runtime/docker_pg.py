"""Disposable PostgreSQL 16 Docker launcher and log-capture helpers."""

from __future__ import annotations

import json
import re
import socket
import subprocess
import time
from typing import Any
from urllib.parse import quote

import psycopg

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.safety import assert_local_host

PG_TUNING_FLAGS: tuple[str, ...] = (
    "shared_preload_libraries=pg_stat_statements,auto_explain",
    "pg_stat_statements.track=all",
    # Leave auto_explain.log_min_duration out of CLI -c flags so ALTER SYSTEM can toggle it.
    "auto_explain.log_analyze=on",
    "auto_explain.log_buffers=on",
    "auto_explain.log_format=json",
    "deadlock_timeout=200ms",
    "log_lock_waits=on",
    "track_io_timing=on",
    "max_connections=150",
    "shared_buffers=256MB",
    "work_mem=8MB",
    "wal_level=minimal",
    "max_wal_senders=0",
    "fsync=off",
    "synchronous_commit=off",
)


class DockerPostgresError(RuntimeError):
    """Raised when Docker Desktop or the disposable Postgres container fails."""


def build_dsn(cfg: PostgresConfig, dbname: str = "postgres") -> str:
    user = quote(cfg.user, safe="")
    password = quote(cfg.password, safe="")
    return f"postgresql://{user}:{password}@{cfg.host}:{cfg.port}/{dbname}"


def _run_cmd(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def find_free_loopback_port(preferred: int) -> int:
    for candidate in [preferred, *range(preferred + 1, preferred + 50)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def check_docker_ready() -> str:
    res = _run_cmd(["docker", "version", "--format", "{{.Server.Version}}"], timeout=30)
    if res.returncode != 0:
        raise DockerPostgresError(
            "Docker daemon is not reachable. Start Docker Desktop and wait for it to finish booting.\n"
            f"Details: {res.stderr.strip() or res.stdout.strip()}"
        )
    return res.stdout.strip()


def _inspect_container(name: str) -> dict[str, Any] | None:
    res = _run_cmd(["docker", "inspect", name], timeout=15)
    if res.returncode != 0:
        return None
    data = json.loads(res.stdout)
    return data[0] if data else None


def _extract_mapped_port(info: dict[str, Any]) -> int | None:
    ports = info.get("NetworkSettings", {}).get("Ports", {}) or {}
    bindings = ports.get("5432/tcp") or []
    for binding in bindings:
        host_port = binding.get("HostPort")
        if host_port:
            return int(host_port)
    # Stopped containers clear NetworkSettings.Ports; read HostConfig.PortBindings instead.
    host_bindings = (info.get("HostConfig", {}).get("PortBindings", {}) or {}).get("5432/tcp") or []
    for binding in host_bindings:
        host_port = binding.get("HostPort")
        if host_port:
            return int(host_port)
    return None


def wait_for_postgres(cfg: PostgresConfig, timeout_s: float = 45.0) -> str:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(build_dsn(cfg, "postgres"), autocommit=True, connect_timeout=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SHOW server_version")
                    row = cur.fetchone()
                    return str(row[0]) if row else "unknown"
        except Exception as exc:  # pragma: no cover - transient startup errors
            last_err = exc
            time.sleep(0.4)
    raise DockerPostgresError(f"PostgreSQL failed to accept connections within {timeout_s}s: {last_err}")


def ensure_postgres(cfg: PostgresConfig, wait_timeout_s: float = 60.0) -> tuple[PostgresConfig, str]:
    """Ensure a disposable loopback PostgreSQL 16 instance is running and return (cfg, version)."""
    assert_local_host(cfg.host, cfg.allow_remote_disposable)

    if cfg.mode == "existing":
        version = wait_for_postgres(cfg, timeout_s=wait_timeout_s)
        return cfg, version

    check_docker_ready()
    info = _inspect_container(cfg.container_name)
    active_cfg = cfg.model_copy(deep=True)

    if info is not None:
        state = info.get("State", {})
        mapped_port = _extract_mapped_port(info)
        labels = info.get("Config", {}).get("Labels", {}) or {}
        if labels.get("dbcheck.managed") != "true":
            raise DockerPostgresError(
                f"Container '{cfg.container_name}' already exists without label dbcheck.managed=true."
            )
        if mapped_port is None:
            raise DockerPostgresError(
                f"Container '{cfg.container_name}' has no host port binding for 5432/tcp."
            )
        active_cfg.port = mapped_port
        if not state.get("Running"):
            start_res = _run_cmd(["docker", "start", cfg.container_name], timeout=30)
            if start_res.returncode != 0:
                raise DockerPostgresError(f"Failed to start {cfg.container_name}: {start_res.stderr}")
        version = wait_for_postgres(active_cfg, timeout_s=wait_timeout_s)
        return active_cfg, version

    active_cfg.port = find_free_loopback_port(cfg.port)
    cmd = [
        "docker",
        "run",
        "-d",
        "--name",
        active_cfg.container_name,
        "--label",
        "dbcheck.managed=true",
        "-p",
        f"127.0.0.1:{active_cfg.port}:5432",
        "-e",
        f"POSTGRES_USER={active_cfg.user}",
        "-e",
        f"POSTGRES_PASSWORD={active_cfg.password}",
        "-e",
        "POSTGRES_DB=postgres",
        active_cfg.image,
        "postgres",
    ]
    for flag in PG_TUNING_FLAGS:
        cmd.extend(["-c", flag])

    res = _run_cmd(cmd, timeout=180)
    if res.returncode != 0:
        raise DockerPostgresError(
            f"Failed to launch {active_cfg.image}: {res.stderr.strip() or res.stdout.strip()}"
        )
    version = wait_for_postgres(active_cfg, timeout_s=wait_timeout_s)
    # Apply default 250ms threshold via ALTER SYSTEM so S2 can lower it to 0ms dynamically.
    set_auto_explain_min_duration(active_cfg, "250ms")
    return active_cfg, version


def remove_container(container_name: str) -> bool:
    info = _inspect_container(container_name)
    if info is None:
        return False
    labels = info.get("Config", {}).get("Labels", {}) or {}
    if labels.get("dbcheck.managed") != "true":
        raise DockerPostgresError(
            f"Refusing to remove container '{container_name}' without dbcheck.managed=true label."
        )
    res = _run_cmd(["docker", "rm", "-f", container_name], timeout=30)
    return res.returncode == 0


def set_auto_explain_min_duration(cfg: PostgresConfig, min_duration: str) -> None:
    """Toggle auto_explain.log_min_duration on the disposable container and reload config."""
    allowed = re.fullmatch(r"\d+(ms|s)?|-1", min_duration)
    if not allowed:
        raise ValueError(f"Invalid auto_explain duration: {min_duration!r}")
    with psycopg.connect(build_dsn(cfg, "postgres"), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"ALTER SYSTEM SET auto_explain.log_min_duration = '{min_duration}'")
            cur.execute("SELECT pg_reload_conf()")


def emit_log_marker(cfg: PostgresConfig, marker: str, dbname: str = "postgres") -> None:
    """Write a synchronous marker line to PostgreSQL's stderr log stream."""
    safe = re.sub(r"[^a-zA-Z0-9_:\-]", "", marker)
    with psycopg.connect(build_dsn(cfg, dbname), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DO $$ BEGIN RAISE LOG 'dbcheck_marker:{safe}'; END $$;")


def _read_tail_file(path: str, tail: int) -> str:
    from collections import deque
    from pathlib import Path

    file_path = Path(path)
    if not file_path.is_file():
        return ""
    with file_path.open("r", encoding="utf-8", errors="replace") as fh:
        return "".join(deque(fh, maxlen=tail))


def log_segment(
    container_name: str,
    start_marker: str,
    end_marker: str,
    tail: int = 5000,
    log_file: str | None = None,
) -> str:
    if log_file:
        combined = _read_tail_file(log_file, tail)
    else:
        res = _run_cmd(["docker", "logs", "--tail", str(tail), container_name], timeout=15)
        combined = f"{res.stdout}\n{res.stderr}"
    start_token = f"dbcheck_marker:{start_marker}"
    end_token = f"dbcheck_marker:{end_marker}"
    start_idx = combined.rfind(start_token)
    if start_idx == -1:
        return ""
    end_idx = combined.find(end_token, start_idx + len(start_token))
    if end_idx == -1:
        return ""
    return combined[start_idx + len(start_token):end_idx]


def read_logs_between_markers(
    container_name: str,
    start_marker: str,
    end_marker: str,
    tail: int = 5000,
    log_file: str | None = None,
) -> list[dict[str, Any]]:
    """Extract auto_explain JSON plan documents logged between two markers."""
    segment = (
        log_segment(container_name, start_marker, end_marker, tail, log_file=log_file)
        if log_file is not None
        else log_segment(container_name, start_marker, end_marker, tail)
    )
    if not segment and tail == 5000:
        # A single N+1 request can emit tens of thousands of auto_explain lines.
        # Bound the retry, and still require both unique markers.
        segment = (
            log_segment(container_name, start_marker, end_marker, 150_000, log_file=log_file)
            if log_file is not None
            else log_segment(container_name, start_marker, end_marker, 150_000)
        )
    plans: list[dict[str, Any]] = []
    # Postgres emits: `LOG:  duration: 1.234 ms  plan:\n\t{ ... }\n`
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        hit = segment.find("plan:\n", pos)
        if hit == -1:
            hit = segment.find("plan: {", pos)
            if hit == -1:
                break
            json_start = hit + len("plan: ")
        else:
            json_start = hit + len("plan:\n")
        # Advance past Postgres's leading tab/whitespace indentation before `{`.
        while json_start < len(segment) and segment[json_start].isspace():
            json_start += 1
        prefix = segment[max(0, hit - 160) : hit]
        dur_match = re.search(r"duration:\s*([0-9.]+)\s*ms", prefix)
        try:
            obj, end_pos = decoder.raw_decode(segment, json_start)
        except json.JSONDecodeError:
            pos = json_start + 1
            continue
        if isinstance(obj, dict) and "Plan" in obj:
            if dur_match and "DurationMs" not in obj:
                obj["DurationMs"] = float(dur_match.group(1))
            plans.append(obj)
        pos = end_pos
    return plans


def explain_generic_queries(
    dsn: str,
    per_q: list[dict[str, Any]],
    max_queries: int = 5,
) -> list[dict[str, Any]]:
    """Fallback using PG16 EXPLAIN (FORMAT JSON, GENERIC_PLAN) when log capture overflows."""
    plans: list[dict[str, Any]] = []
    if not dsn or not per_q:
        return plans
    with psycopg.connect(dsn, autocommit=False) as conn:
        for entry in per_q[:max_queries]:
            raw = str(entry.get("query") or "").strip().rstrip(";")
            if not re.match(r"(?is)^(SELECT|WITH)\b", raw):
                continue
            try:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2s'")
                    cur.execute(f"EXPLAIN (FORMAT JSON, GENERIC_PLAN) {raw}", None)
                    row = cur.fetchone()
                conn.rollback()
                if row and row[0] and isinstance(row[0], list) and isinstance(row[0][0], dict):
                    doc = dict(row[0][0])
                    doc["Query Text"] = raw
                    plans.append(doc)
            except Exception:
                conn.rollback()
                continue
    return plans
