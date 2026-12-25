"""Unit tests for custom seeding safety checks, env isolation, redaction, and row verification."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from psycopg import sql

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn
from dbcheck.runtime.safety import MARKER_TABLE, SafetyError
from dbcheck.seed import custom


class _FakeCursor:
    def __init__(self, tables: list[str], counts: dict[str, int]) -> None:
        self._tables = tables
        self._counts = counts
        self._result: Any = None
        self.executed: list[tuple[Any, Any]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        self.executed.append((query, params))
        if isinstance(query, str) and "pg_catalog.pg_class" in query:
            self._result = [(t,) for t in self._tables]
            return
        if isinstance(query, sql.Composed):
            text = query.as_string(None)
            for tbl, cnt in self._counts.items():
                if sql.Identifier(tbl).as_string(None) in text:
                    self._result = [(cnt,)]
                    return
            self._result = [(0,)]
            return
        self._result = None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._result or [])

    def fetchone(self) -> tuple[Any, ...] | None:
        if isinstance(self._result, list) and self._result:
            return self._result[0]
        return None


class _FakeConn:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return self._cursor


class _FakePipe:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakePopen:
    def __init__(
        self,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
        communicate_side_effects: list[Any] | None = None,
    ) -> None:
        self.pid = 4242
        self.returncode = returncode
        self.stdout = _FakePipe()
        self.stderr = _FakePipe()
        self._out = stdout
        self._err = stderr
        self._effects = list(communicate_side_effects or [])
        self.timeouts: list[float | None] = []

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        self.timeouts.append(timeout)
        if self._effects:
            effect = self._effects.pop(0)
            if isinstance(effect, BaseException):
                raise effect
            return effect
        return self._out, self._err


def _pg_cfg(password: str = "s3cr3t@pw!#1", host: str = "127.0.0.1") -> PostgresConfig:
    return PostgresConfig(host=host, port=55432, user="dbcheck", password=password)


def _mock_db(monkeypatch: pytest.MonkeyPatch, tables: list[str], counts: dict[str, int]) -> _FakeCursor:
    cursor = _FakeCursor(tables, counts)
    monkeypatch.setattr(psycopg, "connect", lambda dsn, autocommit=True: _FakeConn(cursor))
    return cursor


@pytest.mark.parametrize(
    ("platform", "template", "dbname"),
    [
        ("win32", "scale", "dbcheck_tpl_scale"),
        ("linux", "boundary", "dbcheck_tpl_boundary"),
    ],
)
def test_run_custom_seed_success_env_count_and_analyze(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    template: str,
    dbname: str,
) -> None:
    cfg = _pg_cfg()
    dsn = build_dsn(cfg, dbname)
    captured: dict[str, Any] = {}
    proc = _FakePopen(returncode=0)

    monkeypatch.setenv("DATABASE_URL", "postgresql://wrong:bad@remote/prod")
    monkeypatch.setenv("POSTGRES_URL", "postgresql://wrong:bad@remote/prod")
    monkeypatch.setenv("PGHOST", "remote.example.com")
    monkeypatch.setenv("PGHOSTADDR", "10.0.0.9")
    monkeypatch.setenv("PGPORT", "5432")
    monkeypatch.setenv("PGDATABASE", "prod")
    monkeypatch.setenv("PGUSER", "admin")
    monkeypatch.setenv("PGPASSWORD", "ambient-secret")
    monkeypatch.setenv("PGSERVICE", "prod-service")
    monkeypatch.setenv("KEEP_CUSTOM_VAR", "ok")
    monkeypatch.setattr(custom.sys, "platform", platform)
    monkeypatch.setattr(custom, "has_marker_sync", lambda builder, db: db == dbname and builder(db) == dsn)
    monkeypatch.setattr(custom, "kill_process_tree", lambda p: pytest.fail("should not kill clean proc"))

    def fake_popen(cmd: str, **kwargs: Any) -> _FakePopen:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return proc

    monkeypatch.setattr(custom.subprocess, "Popen", fake_popen)
    cursor = _mock_db(monkeypatch, ["users", "OrderItems"], {"users": 5, "OrderItems": 10})

    total = custom.run_custom_seed(cfg, dbname, tmp_path, "python seed.py", template, 2000, 42, timeout_ms=15000)

    assert total == 15
    assert captured["cmd"] == "python seed.py"
    kwargs = captured["kwargs"]
    assert kwargs["shell"] is True
    assert kwargs["cwd"] == str(tmp_path)
    assert proc.timeouts == [15.0]
    if platform == "win32":
        assert kwargs["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP
        assert "start_new_session" not in kwargs
    else:
        assert kwargs["start_new_session"] is True
        assert "creationflags" not in kwargs

    env = kwargs["env"]
    assert env["DATABASE_URL"] == dsn
    assert env["POSTGRES_URL"] == dsn
    assert env["PGHOST"] == cfg.host
    assert env["PGPORT"] == str(cfg.port)
    assert env["PGDATABASE"] == dbname
    assert env["PGUSER"] == cfg.user
    assert env["PGPASSWORD"] == cfg.password
    assert env["DBCHECK_TEMPLATE"] == template
    assert env["DBCHECK_SCALE_ROWS"] == "2000"
    assert env["DBCHECK_PRNG_SEED"] == "42"
    assert "PGHOSTADDR" not in env
    assert "PGSERVICE" not in env
    assert env["KEEP_CUSTOM_VAR"] == "ok"

    assert cursor.executed[0][1] == (MARKER_TABLE,)
    assert isinstance(cursor.executed[2][0], sql.Composed)
    assert '"public"."OrderItems"' in cursor.executed[2][0].as_string(None)
    assert cursor.executed[-1] == ("ANALYZE", None)


@pytest.mark.parametrize(
    ("template", "dbname", "exc_type"),
    [
        ("empty", "dbcheck_tpl_empty", ValueError),
        ("other", "dbcheck_tpl_scale", ValueError),
        ("scale", "dbcheck_tpl_boundary", SafetyError),
        ("boundary", "dbcheck_tpl_scale", SafetyError),
        ("scale", "dbcheck_tpl_empty", SafetyError),
        ("scale", "dbcheck_tmp_s1", SafetyError),
        ("scale", "postgres", SafetyError),
    ],
)
def test_rejects_invalid_template_or_mismatched_dbname(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    template: str,
    dbname: str,
    exc_type: type[Exception],
) -> None:
    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: pytest.fail("should not touch db"))
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: pytest.fail("should not spawn"))

    with pytest.raises(exc_type):
        custom.run_custom_seed(_pg_cfg(), dbname, tmp_path, "python seed.py", template, 100, 7)


@pytest.mark.parametrize(
    ("command", "scale_rows", "timeout_ms"),
    [
        ("", 100, 1000),
        ("   ", 100, 1000),
        ("python seed.py", -1, 1000),
        ("python seed.py", 100, 0),
    ],
)
def test_rejects_bad_arguments(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: str,
    scale_rows: int,
    timeout_ms: int,
) -> None:
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: pytest.fail("should not spawn"))
    with pytest.raises(ValueError):
        custom.run_custom_seed(
            _pg_cfg(), "dbcheck_tpl_scale", tmp_path, command, "scale", scale_rows, 7, timeout_ms=timeout_ms
        )


def test_rejects_remote_host_and_missing_marker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: pytest.fail("should not spawn"))
    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: pytest.fail("should fail host check first"))

    with pytest.raises(SafetyError):
        custom.run_custom_seed(
            _pg_cfg(host="prod.db.example.com"),
            "dbcheck_tpl_scale",
            tmp_path,
            "python seed.py",
            "scale",
            100,
            42,
        )

    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: False)
    with pytest.raises(SafetyError, match=MARKER_TABLE):
        custom.run_custom_seed(
            _pg_cfg(), "dbcheck_tpl_scale", tmp_path, "python seed.py", "scale", 100, 42
        )


@pytest.mark.parametrize(
    ("tables", "counts"),
    [
        (["users", "orders"], {"users": 0, "orders": 0}),
        ([], {}),
    ],
)
def test_rejects_empty_database_without_analyze(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tables: list[str],
    counts: dict[str, int],
) -> None:
    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: True)
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: _FakePopen(returncode=0))
    cursor = _mock_db(monkeypatch, tables, counts)

    with pytest.raises(RuntimeError, match="0 public rows"):
        custom.run_custom_seed(_pg_cfg(), "dbcheck_tpl_scale", tmp_path, "python seed.py", "scale", 100, 42)

    assert not any(q == "ANALYZE" for q, _ in cursor.executed)


def test_nonzero_exit_redacts_credentials_before_truncation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    password = "s3cr3t@pw!#1"
    encoded = quote(password, safe="")
    cfg = _pg_cfg(password=password)
    dsn = build_dsn(cfg, "dbcheck_tpl_scale")
    # Put raw password straddling the -500 tail boundary so naive slice-then-redact leaks its suffix.
    boundary_stderr = f"{password}" + ("x" * 494)
    stdout = f"connecting {dsn} password={password}"
    cmd = f"seed --dsn {dsn} --pw {encoded}"

    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: True)
    monkeypatch.setattr(
        custom.subprocess,
        "Popen",
        lambda *a, **kw: _FakePopen(returncode=2, stdout=stdout, stderr=boundary_stderr),
    )

    with pytest.raises(RuntimeError) as exc_info:
        custom.run_custom_seed(cfg, "dbcheck_tpl_scale", tmp_path, cmd, "scale", 100, 42)

    msg = str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert "exit 2" in msg
    assert password not in msg
    assert encoded not in msg
    assert dsn not in msg
    assert "pw!#1" not in msg


def test_timeout_kills_process_tree_and_redacts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    password = "timeout-secret-pw"
    cfg = _pg_cfg(password=password)
    dsn = build_dsn(cfg, "dbcheck_tpl_scale")
    killed: list[Any] = []
    proc = _FakePopen(
        communicate_side_effects=[
            subprocess.TimeoutExpired(cmd=f"seed {dsn}", timeout=1.0),
            (f"out {password}", f"err {dsn}"),
        ]
    )

    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: True)
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(custom, "kill_process_tree", lambda p: killed.append(p))

    with pytest.raises(RuntimeError) as exc_info:
        custom.run_custom_seed(
            cfg, "dbcheck_tpl_scale", tmp_path, f"seed {password}", "scale", 100, 42, timeout_ms=1000
        )

    msg = str(exc_info.value)
    assert killed == [proc]
    assert proc.timeouts == [1.0, 5]
    assert exc_info.value.__cause__ is None
    assert "timed out after 1000ms" in msg
    assert password not in msg
    assert dsn not in msg


def test_timeout_closes_pipes_if_drain_times_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    killed: list[Any] = []
    proc = _FakePopen(
        communicate_side_effects=[
            subprocess.TimeoutExpired(cmd="seed", timeout=1.0),
            subprocess.TimeoutExpired(cmd="seed", timeout=5.0),
        ]
    )
    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: True)
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(custom, "kill_process_tree", lambda p: killed.append(p))

    with pytest.raises(RuntimeError, match="timed out after 1000ms"):
        custom.run_custom_seed(
            _pg_cfg(), "dbcheck_tpl_scale", tmp_path, "python seed.py", "scale", 100, 42, timeout_ms=1000
        )

    assert killed == [proc]
    assert proc.stdout.closed is True
    assert proc.stderr.closed is True


def test_spawn_oserror_and_psycopg_error_redact_credentials(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    password = "err-secret-pw"
    cfg = _pg_cfg(password=password)
    dsn = build_dsn(cfg, "dbcheck_tpl_scale")
    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: True)

    def fail_popen(*args: Any, **kwargs: Any) -> Any:
        raise OSError(f"cannot run {dsn} with {password}")

    monkeypatch.setattr(custom.subprocess, "Popen", fail_popen)
    with pytest.raises(RuntimeError) as spawn_exc:
        custom.run_custom_seed(cfg, "dbcheck_tpl_scale", tmp_path, "python seed.py", "scale", 100, 42)
    assert spawn_exc.value.__cause__ is None
    assert password not in str(spawn_exc.value)
    assert dsn not in str(spawn_exc.value)

    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: _FakePopen(returncode=0))

    def fail_connect(*args: Any, **kwargs: Any) -> Any:
        raise psycopg.OperationalError(f"auth failed for {dsn} password={password}")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    with pytest.raises(RuntimeError) as db_exc:
        custom.run_custom_seed(cfg, "dbcheck_tpl_scale", tmp_path, "python seed.py", "scale", 100, 42)
    assert db_exc.value.__cause__ is None
    assert password not in str(db_exc.value)
    assert dsn not in str(db_exc.value)


def test_keyboard_interrupt_kills_process_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    killed: list[Any] = []
    proc = _FakePopen(communicate_side_effects=[KeyboardInterrupt()])
    monkeypatch.setattr(custom, "has_marker_sync", lambda *_: True)
    monkeypatch.setattr(custom.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(custom, "kill_process_tree", lambda p: killed.append(p))

    with pytest.raises(KeyboardInterrupt):
        custom.run_custom_seed(_pg_cfg(), "dbcheck_tpl_scale", tmp_path, "python seed.py", "scale", 100, 42)

    assert killed == [proc]
