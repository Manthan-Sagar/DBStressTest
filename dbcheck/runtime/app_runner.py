"""Target HTTP app process supervisor with isolated DB env and ring-buffer logs."""

from __future__ import annotations

import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import httpx

from dbcheck.runtime.local_http import local_client
from dbcheck.config.schema import AppConfig, PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn
from dbcheck.runtime.proc_kill import kill_process_tree
from dbcheck.runtime.safety import assert_local_host, assert_managed_db_name


def allocate_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _resolve_python_executable(repo_root: Path) -> str:
    return sys.executable


class AppProcess:
    """Running target backend bound to a single disposable PostgreSQL DB."""

    def __init__(
        self,
        proc: subprocess.Popen[str],
        port: int,
        base_url: str,
        logs: deque[str],
        reader_thread: threading.Thread,
    ) -> None:
        self.proc = proc
        self.port = port
        self.base_url = base_url
        self._logs = logs
        self._reader_thread = reader_thread

    def recent_logs(self, lines: int = 20) -> str:
        items = list(self._logs)[-lines:]
        return "".join(items)

    def stop(self) -> None:
        kill_process_tree(self.proc)
        self._reader_thread.join(timeout=2)

    def __enter__(self) -> AppProcess:
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()


def start_app(
    app_cfg: AppConfig,
    pg_cfg: PostgresConfig,
    dbname: str,
    repo_root: Path,
) -> AppProcess:
    """Spawn target server pointing exclusively at the disposable DB and wait for readiness."""
    assert_local_host(pg_cfg.host, pg_cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)

    port = allocate_free_port()
    base_url = f"http://127.0.0.1:{port}"
    python_exe = _resolve_python_executable(repo_root)
    dsn = build_dsn(pg_cfg, dbname)

    cmd_str = (
        app_cfg.start_command.replace("${PYTHON}", python_exe)
        .replace("${PORT}", str(port))
        .replace("{PORT}", str(port))
    )
    args = shlex.split(cmd_str, posix=(sys.platform != "win32"))
    # Strip wrapping quotes left by posix=False splitting on Windows paths.
    args = [arg.strip('"') for arg in args]

    # Build isolated env: inherit OS basics, drop ambient DATABASE_URL/PG* leaks, override strictly.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {"PGHOSTADDR", "PGSERVICE", "DATABASE_URL", "POSTGRES_URL", "PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD"}
    }
    env.update(
        {
            "DATABASE_URL": dsn,
            "POSTGRES_URL": dsn,
            "PGHOST": pg_cfg.host,
            "PGPORT": str(pg_cfg.port),
            "PGDATABASE": dbname,
            "PGUSER": pg_cfg.user,
            "PGPASSWORD": pg_cfg.password,
            "PORT": str(port),
            "HOST": "127.0.0.1",
            "PYTHONUNBUFFERED": "1",
            "DBCHECK_MANAGED": "1",
        }
    )
    for k, v in app_cfg.env.items():
        value = v.replace("${PORT}", str(port)).replace("${DATABASE_URL}", dsn)

        if k.upper() in {"DATABASE_URL", "POSTGRES_URL", "PGHOST", "PGPORT", "PGDATABASE",
                         "PGUSER", "PGPASSWORD", "PGHOSTADDR", "PGSERVICE", "HOST", "PORT"}:
            if value != env.get(k.upper()):
                raise ValueError(f"app.env cannot override managed setting {k}")
            continue
        env[k] = value

    popen_kwargs: dict[str, object] = {
        "cwd": str(repo_root),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(args, **popen_kwargs)  # type: ignore[arg-type]
    logs: deque[str] = deque(maxlen=200)

    def _drain() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            logs.append(line)

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()

    app = AppProcess(proc=proc, port=port, base_url=base_url, logs=logs, reader_thread=reader)
    deadline = time.monotonic() + (app_cfg.startup_timeout_ms / 1000.0)
    health_url = f"{base_url}{app_cfg.health_path}"

    with local_client(timeout=1.5) as client:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                reader.join(timeout=1)
                raise RuntimeError(
                    f"Target app exited early (code {proc.returncode}).\n"
                    f"Command: {cmd_str}\nLogs:\n{app.recent_logs(40)}"
                )
            try:
                resp = client.get(health_url)
                if resp.status_code < 500:
                    return app
            except httpx.HTTPError:
                pass
            time.sleep(0.1)

    app.stop()
    raise RuntimeError(
        f"Target app did not respond at {health_url} within {app_cfg.startup_timeout_ms}ms.\n"
        f"Command: {cmd_str}\nLogs:\n{app.recent_logs(40)}"
    )
