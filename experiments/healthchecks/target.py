"""Bridge dbcheck's disposable PostgreSQL settings to an unmodified Healthchecks v5.1 checkout."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys
import uuid

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

if os.environ.get("PGHOST") != "127.0.0.1" or not os.environ.get("PGDATABASE", "").startswith(
    ("dbcheck_tmp_", "dbcheck_tpl_")
):
    raise RuntimeError("Expected a disposable local database")

PORT = os.environ.get("PORT", "8000")
INTEGRATION_VARS = (
    "APPRISE_ENABLED",
    "MATTERMOST_ENABLED",
    "MSTEAMS_ENABLED",
    "OPSGENIE_ENABLED",
    "PAGERTREE_ENABLED",
    "PD_ENABLED",
    "PROMETHEUS_ENABLED",
    "ROCKETCHAT_ENABLED",
    "SHELL_ENABLED",
    "SLACK_ENABLED",
    "SPIKE_ENABLED",
    "VICTOROPS_ENABLED",
    "WEBHOOKS_ENABLED",
    "ZULIP_ENABLED",
    "INTEGRATIONS_ALLOW_PRIVATE_IPS",
    "REGISTRATION_OPEN",
    "USE_PAYMENTS",
    "DEBUG",
)
for var in INTEGRATION_VARS:
    os.environ[var] = "False"

for var in (
    "EMAIL_HOST",
    "EMAIL_HOST_USER",
    "EMAIL_HOST_PASSWORD",
    "DISCORD_CLIENT_ID",
    "DISCORD_CLIENT_SECRET",
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "MATRIX_HOMESERVER",
    "MATRIX_ACCESS_TOKEN",
    "NTFY_SH_TOKEN",
    "PUSHOVER_API_TOKEN",
    "PUSHBULLET_CLIENT_ID",
    "PUSHBULLET_CLIENT_SECRET",
    "SIGNAL_CLI_SOCKET",
    "SLACK_CLIENT_ID",
    "SLACK_CLIENT_SECRET",
    "TELEGRAM_TOKEN",
    "TWILIO_ACCOUNT",
    "TWILIO_AUTH",
    "TRELLO_APP_KEY",
    "S3_BUCKET",
    "S3_ENDPOINT",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "STATSD_HOST",
):
    os.environ.pop(var, None)

os.environ.update(
    DJANGO_SETTINGS_MODULE="hc.settings",
    DB="postgres",
    DB_HOST=os.environ["PGHOST"],
    DB_PORT=os.environ["PGPORT"],
    DB_NAME=os.environ["PGDATABASE"],
    DB_USER=os.environ["PGUSER"],
    DB_PASSWORD=os.environ["PGPASSWORD"],
    DB_SSLMODE="disable",
    DB_CONN_MAX_AGE="0",
    ALLOWED_HOSTS="127.0.0.1,localhost",
    SITE_ROOT=f"http://127.0.0.1:{PORT}",
    PING_ENDPOINT=f"http://127.0.0.1:{PORT}/ping/",
    SECRET_KEY=secrets.token_hex(32),
)

import django  # noqa: E402

django.setup()

from django.contrib.auth.models import User  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402
from hc.accounts.models import Profile, Project  # noqa: E402
from hc.api.models import Check, Ping  # noqa: E402

TARGET_CHECK_UUID = uuid.UUID("00000000-0000-4000-8000-000000000001")
HISTORY_CHECK_UUID = uuid.UUID("00000000-0000-4000-8000-000000000002")


def seed() -> None:
    if os.environ["PGDATABASE"] != "dbcheck_tpl_scale":
        raise RuntimeError("Only the scale template is supported")
    flows = json.loads((ROOT / "dbcheck.flows.json").read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in flows["flows"]}
    api_key = by_id["checks_list_explain"]["steps"][0]["headers"]["X-Api-Key"]
    if len(api_key) != 32:
        raise ValueError("Healthchecks API key must be exactly 32 characters")

    n = int(os.environ.get("DBCHECK_SCALE_ROWS", "2000"))
    if n < 100:
        raise ValueError("Use at least 100 accounts")

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    users = User.objects.bulk_create(
        [
            User(
                username=f"monitor{i}",
                email=f"monitor{i}@example.invalid",
                password="!",
                date_joined=start,
            )
            for i in range(n)
        ],
        batch_size=1000,
    )
    Profile.objects.bulk_create(
        [
            Profile(
                user=u,
                ping_log_limit=100,
                check_limit=10000,
                reports="off",
                nag_period=timedelta(0),
            )
            for u in users
        ],
        batch_size=1000,
    )
    projects = Project.objects.bulk_create(
        [
            Project(
                name="Local Benchmark Project" if i == 0 else f"Project {i}",
                owner=u,
                api_key=api_key if i == 0 else "",
                badge_key=f"badge-{i}",
                ping_key=f"pingkey{i}",
                show_slugs=False,
            )
            for i, u in enumerate(users)
        ],
        batch_size=1000,
    )

    check_rows: list[Check] = [
        Check(
            code=TARGET_CHECK_UUID,
            name="parallel-ping-target",
            slug="parallel-ping-target",
            tags="local parallel",
            project=projects[0],
            created=start,
            kind="simple",
            timeout=timedelta(days=1),
            grace=timedelta(hours=1),
            status="new",
            n_pings=0,
        ),
        Check(
            code=HISTORY_CHECK_UUID,
            name="history-target",
            slug="history-target",
            tags="local history",
            project=projects[0],
            created=start,
            kind="simple",
            timeout=timedelta(days=1),
            grace=timedelta(hours=1),
            status="up",
            n_pings=100,
            last_ping=start + timedelta(seconds=100),
        ),
    ]
    for i in range(2, 100):
        tag_str = "local batch" if i % 5 == 0 else f"batch group-{i % 10}"
        check_rows.append(
            Check(
                name=f"check-p0-{i}",
                slug=f"check-p0-{i}",
                tags=tag_str,
                project=projects[0],
                created=start,
                kind="simple",
                timeout=timedelta(days=1),
                grace=timedelta(hours=1),
                status="up",
                n_pings=10,
                last_ping=start + timedelta(seconds=10),
            )
        )
    for p_idx in range(1, n):
        proj = projects[p_idx]
        for j in range(5):
            check_rows.append(
                Check(
                    name=f"check-p{p_idx}-{j}",
                    slug=f"check-p{p_idx}-{j}",
                    tags="other" if j % 2 == 0 else "local other",
                    project=proj,
                    created=start,
                    kind="simple",
                    timeout=timedelta(days=1),
                    grace=timedelta(hours=1),
                    status="up",
                    n_pings=4,
                    last_ping=start + timedelta(seconds=4),
                )
            )
    checks = Check.objects.bulk_create(check_rows, batch_size=1000)

    ping_rows: list[Ping] = []
    history_check = checks[1]
    for k in range(1, 101):
        ping_rows.append(
            Ping(
                owner=history_check,
                n=k,
                created=start + timedelta(seconds=k),
                scheme="http",
                remote_addr="127.0.0.1",
                method="POST",
                ua="synthetic-seed/1.0",
                body_raw=b"",
            )
        )
    for c in checks[2:100]:
        for k in range(1, 11):
            ping_rows.append(
                Ping(
                    owner=c,
                    n=k,
                    created=start + timedelta(seconds=k),
                    scheme="http",
                    remote_addr="127.0.0.1",
                    method="POST",
                    ua="synthetic-seed/1.0",
                    body_raw=b"",
                )
            )
    for c in checks[100:]:
        for k in range(1, 5):
            ping_rows.append(
                Ping(
                    owner=c,
                    n=k,
                    created=start + timedelta(seconds=k),
                    scheme="http",
                    remote_addr="127.0.0.1",
                    method="POST",
                    ua="synthetic-seed/1.0",
                    body_raw=b"",
                )
            )
    Ping.objects.bulk_create(ping_rows, batch_size=2000)
    with connection.cursor() as cur:
        cur.execute("ANALYZE")
    print(
        "Fixture:",
        json.dumps(
            {
                "users": User.objects.count(),
                "projects": Project.objects.count(),
                "checks": Check.objects.count(),
                "pings": Ping.objects.count(),
            }
        ),
    )


action = sys.argv[1]
if action == "migrate":
    call_command("migrate", interactive=False, verbosity=0)
elif action == "serve":
    call_command("runserver", "127.0.0.1:" + PORT, use_reloader=False)
elif action == "seed":
    seed()
else:
    raise ValueError(f"Unknown action: {action}")
