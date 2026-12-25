"""Auto-detect migrations, stack, and start command for PostgreSQL repositories."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class DetectedRepo:
    stack: str
    sql_dir: str | None
    migration_command: str | None
    start_command: str
    health_path: str = "/health"
    warnings: list[str] | None = None


def detect_repo(repo_root: Path) -> DetectedRepo:
    warnings: list[str] = []
    sql_dir: str | None = None
    migration_command: str | None = None

    for candidate in ("migrations", "db/migrations", "sql/migrations"):
        cand_path = repo_root / candidate
        if cand_path.is_dir() and any(cand_path.glob("*.sql")):
            sql_dir = candidate
            break

    if (repo_root / "prisma" / "migrations").is_dir():
        migration_command = "npx prisma migrate deploy"
    elif (repo_root / "drizzle").is_dir():
        migration_command = "npx drizzle-kit migrate"
    elif (repo_root / "alembic.ini").is_file():
        migration_command = "alembic upgrade head"

    # Python FastAPI / ASGI detection
    for app_file in ("app.py", "main.py", "src/app.py", "src/main.py"):
        if (repo_root / app_file).is_file():
            content = (repo_root / app_file).read_text(encoding="utf-8", errors="ignore")
            if "FastAPI" in content:
                mod = app_file[:-3].replace("/", ".")
                return DetectedRepo(
                    stack="python-fastapi",
                    sql_dir=sql_dir,
                    migration_command=migration_command,
                    start_command=f"${{PYTHON}} -m uvicorn {mod}:app --host 127.0.0.1 --port ${{PORT}}",
                    health_path="/health",
                    warnings=warnings,
                )

    # Node.js detection
    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
        scripts = data.get("scripts", {}) or {}
        start = scripts.get("start") or scripts.get("dev") or "node server.js"
        if "start" not in scripts:
            warnings.append("TODO_VERIFY: No scripts.start found in package.json; fell back to dev/default.")
        return DetectedRepo(
            stack="node",
            sql_dir=sql_dir,
            migration_command=migration_command,
            start_command=start,
            health_path="/health",
            warnings=warnings,
        )

    warnings.append("TODO_VERIFY: Could not confidently detect start command.")
    return DetectedRepo(
        stack="unknown",
        sql_dir=sql_dir,
        migration_command=migration_command,
        start_command="${PYTHON} -m uvicorn app:app --host 127.0.0.1 --port ${PORT}",
        health_path="/health",
        warnings=warnings,
    )
