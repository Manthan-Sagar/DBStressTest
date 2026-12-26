"""Prepare isolated Shlink 5.2.1 eval environments for paired AI-only vs AI+dbcheck runs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import apply_migrations, create_managed_db, drop_managed_db

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BLIND_SHLINK = ROOT.parent / "dbcheck-blind-shlink"
TARGET_PY = ROOT / "experiments" / "blind" / "shlink" / "target.py"
ARM_B_DIR = ROOT.parent / "dbcheck-eval-shlink-b"
API_KEY_FILE = BLIND_SHLINK / ".dbcheck" / "api_key.txt"


def prepare() -> None:
    pg, ver = ensure_postgres(PostgresConfig(containerName="dbcheck-pg16", port=55432))
    print("PG", ver)
    # 1. Fresh DB for Arm A (AI alone).
    dbn = "dbcheck_tmp_eval_a"
    drop_managed_db(pg, dbn)
    create_managed_db(pg, dbn, role="tmp")
    cmd = f'"{sys.executable}" "{TARGET_PY}"'
    apply_migrations(pg, dbn, BLIND_SHLINK, command=cmd + " migrate", timeout_ms=120000)
    sys.path.insert(0, str(TARGET_PY.parent))
    import target as shlink_target
    env = os.environ.copy()
    env.update(PGHOST=pg.host, PGPORT=str(pg.port), PGDATABASE="dbcheck_tpl_scale", PGUSER=pg.user, PGPASSWORD=pg.password, DATABASE_URL=build_dsn(pg, dbn), DBCHECK_SCALE_ROWS="2000")
    shlink_target._seed(env)

    # 2. Fresh minimal sibling repo for Arm B (AI+dbcheck cold/warm), sharing target.py + api_key.
    ARM_B_DIR.mkdir(exist_ok=True)
    if not (ARM_B_DIR / ".git").exists():
        (ARM_B_DIR / "version.txt").write_text("shlink 5.2.1 d7db35353ebc99b2f61de69234d737544024387b\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(ARM_B_DIR), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(ARM_B_DIR), "add", "version.txt"], check=True)
        subprocess.run(["git", "-C", str(ARM_B_DIR), "-c", "user.name=bench", "-c", "user.email=bench@local", "commit", "-qm", "pin"], check=True)
    (ARM_B_DIR / ".dbcheck").mkdir(exist_ok=True)
    shutil.copyfile(API_KEY_FILE, ARM_B_DIR / ".dbcheck" / "api_key.txt")
    cfg = json.loads((BLIND_SHLINK / "dbcheck.config.json").read_text(encoding="utf-8"))
    (ARM_B_DIR / "dbcheck.config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(BLIND_SHLINK / "dbcheck.init.md", ARM_B_DIR / "dbcheck.init.md")
    (ARM_B_DIR / "dbcheck.flows.json").unlink(missing_ok=True)
    print("EVAL_READY", "arm_a_dsn=", build_dsn(pg, dbn), "arm_b_dir=", ARM_B_DIR)


def start_arm_a() -> None:
    pg, _ = ensure_postgres(PostgresConfig(containerName="dbcheck-pg16", port=55432))
    dbn = "dbcheck_tmp_eval_a"
    subprocess.run(["docker", "rm", "-f", "dbcheck-eval-shlink-a"], capture_output=True, check=False)
    api_key = API_KEY_FILE.read_text(encoding="utf-8").strip()
    cenv = {
        "DEFAULT_DOMAIN": "s.local", "IS_HTTPS_ENABLED": "false", "TIMEZONE": "UTC",
        "DB_DRIVER": "postgres", "DB_HOST": "host.docker.internal", "DB_PORT": str(pg.port),
        "DB_USER": pg.user, "DB_PASSWORD": pg.password, "DB_NAME": dbn,
        "INITIAL_API_KEY": api_key, "GEOLITE_LICENSE_KEY": "", "ANONYMIZE_REMOTE_ADDR": "true",
        "TRACK_ORPHAN_VISITS": "false", "AUTO_RESOLVE_TITLES": "false",
        "WEB_WORKER_NUM": "1", "TASK_WORKER_NUM": "1", "MATOMO_ENABLED": "false", "PORT": "8080",
    }
    cmd = [
        "docker", "run", "-d", "--rm", "--name", "dbcheck-eval-shlink-a",
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=eval-shlink-a",
        "-p", "127.0.0.1:53301:8080",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.append("shlinkio/shlink@sha256:541d6ac3d3465e82588b716a48b3aa0d43ae5fec7c8b01ec78e8b185bef651f1")
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    subprocess.run(cmd, env=proc_env, check=True)
    import time, httpx
    for _ in range(60):
        try:
            if httpx.get("http://127.0.0.1:53301/rest/health", timeout=2, trust_env=False).status_code == 200:
                print("ARM_A_UP http://127.0.0.1:53301")
                return
        except httpx.HTTPError:
            time.sleep(0.5)
    raise RuntimeError("Arm A Shlink did not become healthy")


def stop_arm_a() -> None:
    res = subprocess.run(["docker", "inspect", "--format", "{{json .Config.Labels}}", "dbcheck-eval-shlink-a"], capture_output=True, text=True, check=False)
    if res.returncode == 0 and "eval-shlink-a" in res.stdout:
        subprocess.run(["docker", "rm", "-f", "dbcheck-eval-shlink-a"], capture_output=True, check=False)


if __name__ == "__main__":
    {"prepare": prepare, "start-a": start_arm_a, "stop-a": stop_arm_a}[sys.argv[1]]()
