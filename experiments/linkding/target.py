"""Bridge dbcheck's disposable PostgreSQL settings to an unmodified Linkding checkout."""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

root = Path.cwd()
sys.path.insert(0, str(root))
if os.environ["PGHOST"] != "127.0.0.1" or not os.environ["PGDATABASE"].startswith(
    ("dbcheck_tmp_", "dbcheck_tpl_")
):
    raise RuntimeError("Expected a local dbcheck database")
for key in ["HOST", "PORT", "DATABASE", "USER", "PASSWORD"]:
    os.environ["LD_DB_" + key] = os.environ["PG" + key]
os.environ.update(LD_DB_ENGINE="postgres", DJANGO_SETTINGS_MODULE="bookmarks.settings.prod")
import django

django.setup()
from django.core.management import call_command
from django.db import connection
from bookmarks.models import ApiToken, Bookmark, Tag, User, UserProfile
from bookmarks.utils import normalize_url


def seed():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    users = User.objects.bulk_create([
        User(username=f"reader{i}", password="!", date_joined=start) for i in range(2000)
    ])
    UserProfile.objects.bulk_create([UserProfile(user=u, enable_sharing=True) for u in users])
    ApiToken.objects.create(user=users[0], key=os.environ["FIXTURE_TOKEN"], name="local")
    tags = Tag.objects.bulk_create([
        Tag(owner=users[0], name=f"topic{i}", date_added=start) for i in range(60)
    ])
    rows = []
    for i in range(60000):
        # A large personal library, plus smaller libraries for other users.
        owner = users[0] if i < 20000 else users[1 + (i - 20000) % 1999]
        url = f"https://example.invalid/reading/{i}"
        added = start + timedelta(seconds=(i if i < 19800 else 19800 if i < 20000 else i))
        rows.append(Bookmark(owner=owner, url=url, url_normalized=normalize_url(url),
                             title=f"Article {i}", date_added=added, date_modified=added,
                             is_archived=i % 101 == 0, shared=i % 37 == 0))
    Bookmark.objects.bulk_create(rows, batch_size=1000)
    through = Bookmark.tags.through
    through.objects.bulk_create([
        through(bookmark_id=row.pk, tag_id=tags[(i + j) % len(tags)].pk)
        for i, row in enumerate(rows[:20000]) for j in (0, 7)
    ], batch_size=2000)
    with connection.cursor() as cur:
        cur.execute("ANALYZE")
    print("Fixture:", User.objects.count(), Bookmark.objects.count(), through.objects.count())


action = sys.argv[1]
if action == "migrate":
    call_command("migrate", interactive=False, verbosity=0)
elif action == "serve":
    call_command("runserver", "127.0.0.1:" + os.environ["PORT"], use_reloader=False)
elif action == "seed":
    seed()
elif action == "audit":
    # Observe SQL at Django's own boundary, independent of dbcheck and its plan parser.
    import json
    from django.test import Client
    from django.test.utils import CaptureQueriesContext

    client = Client(HTTP_AUTHORIZATION="Token " + os.environ["FIXTURE_TOKEN"])
    audit = {}
    for path in json.loads(os.environ["AUDIT_PATHS"]):
        audit[path] = {}
        for limit in (5, 50):
            with CaptureQueriesContext(connection) as queries:
                response = client.get(path, {"limit": limit})
            assert response.status_code == 200, response.status_code
            data = response.json()
            entry = {"count": data["count"], "returned": len(data["results"]),
                     "sql_calls": len(queries), "plans": []}
            audit[path][limit] = entry
            for query in queries:
                sql = query["sql"]
                if not sql.startswith("SELECT") or 'FROM "bookmarks_bookmark"' not in sql:
                    continue
                with connection.cursor() as cur:
                    cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
                    plan = cur.fetchone()[0][0]
                entry["plans"].append({"sql": sql, "plan": plan})
    with connection.cursor() as cur:
        cur.execute("SELECT indexdef FROM pg_indexes WHERE tablename='bookmarks_bookmark'")
        audit["indexes"] = [r[0] for r in cur.fetchall()]
    audit["owner"] = User.objects.get(username="reader0").pk
    Path(os.environ["AUDIT_OUT"]).write_text(json.dumps(audit, indent=2))
