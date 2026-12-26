"""Bridge dbcheck's disposable PostgreSQL settings to unmodified Paperless-ngx v3.6.3."""
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import secrets
import sys

ROOT = Path.cwd()
HOST = os.environ["PGHOST"]
DBNAME = os.environ["PGDATABASE"]
if HOST != "127.0.0.1" or not DBNAME.startswith(("dbcheck_tpl_", "dbcheck_tmp_")):
    raise RuntimeError("Expected a disposable local dbcheck database")

SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

STATE_DIR = ROOT / ".dbcheck"
SECRET_FILE = STATE_DIR / "secret_key"
for sub in ("data", "media", "consume", "scratch", "log"):
    (STATE_DIR / sub).mkdir(parents=True, exist_ok=True)
if not SECRET_FILE.exists():
    SECRET_FILE.write_text(secrets.token_urlsafe(48), encoding="utf8")

os.environ.update(
    DJANGO_SETTINGS_MODULE="paperless.settings",
    PAPERLESS_SECRET_KEY=SECRET_FILE.read_text(encoding="utf8").strip(),
    PAPERLESS_DISABLE_DBHANDLER="true",
    PAPERLESS_CACHE_BACKEND="django.core.cache.backends.locmem.LocMemCache",
    PAPERLESS_CHANNELS_BACKEND="channels.layers.InMemoryChannelLayer",
    PAPERLESS_DB_READ_CACHE_ENABLED="no",
    PAPERLESS_AI_ENABLED="NO",
    PAPERLESS_TIKA_ENABLED="NO",
    PAPERLESS_ENABLE_UPDATE_CHECK="NO",
    PAPERLESS_EMAIL_HOST="localhost",
    PAPERLESS_EMAIL_HOST_USER="",
    PAPERLESS_OCR_MODE="off",
    PAPERLESS_TOKEN_THROTTLE_RATE="1000/min",
    PAPERLESS_AUDIT_LOG_ENABLED="true",
    PAPERLESS_TIME_ZONE="UTC",
    PAPERLESS_ALLOWED_HOSTS="127.0.0.1,localhost",
    PAPERLESS_DATA_DIR=str(STATE_DIR / "data"),
    PAPERLESS_MEDIA_ROOT=str(STATE_DIR / "media"),
    PAPERLESS_CONSUMPTION_DIR=str(STATE_DIR / "consume"),
    PAPERLESS_SCRATCH_DIR=str(STATE_DIR / "scratch"),
    PAPERLESS_LOGGING_DIR=str(STATE_DIR / "log"),
    PAPERLESS_DBENGINE="postgresql",
    PAPERLESS_DBHOST=HOST,
    PAPERLESS_DBPORT=os.environ["PGPORT"],
    PAPERLESS_DBNAME=DBNAME,
    PAPERLESS_DBUSER=os.environ["PGUSER"],
    PAPERLESS_DBPASS=os.environ["PGPASSWORD"],
    PAPERLESS_DBSSLMODE="disable",
)

import django

django.setup()
from django.contrib.auth.models import Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection, transaction
from guardian.models import UserObjectPermission
from rest_framework.authtoken.models import Token

from documents.models import Correspondent, Document, DocumentType, StoragePath, Tag

TAG_SPECS = [
    ("alpha", False),
    ("beta", False),
    ("gamma", False),
    ("delta", False),
    ("inbox-a", True),
    ("inbox-b", True),
    ("grp-0", False),
    ("grp-1", False),
    ("grp-2", False),
    ("other-a", False),
    ("other-b", False),
    ("unused", False),
]


def _read_token() -> str:
    token = os.environ.get("FIXTURE_TOKEN")
    if token:
        return token
    flows = json.loads((ROOT / "dbcheck.flows.json").read_text(encoding="utf8"))
    auth = flows["flows"][0]["steps"][0]["headers"]["Authorization"]
    return auth.removeprefix("Token ")


def seed() -> None:
    template = os.environ.get("DBCHECK_TEMPLATE", "scale")
    scale = int(os.environ.get("DBCHECK_SCALE_ROWS", "2000"))
    if template == "boundary":
        scale = 40
    if scale < 40:
        raise ValueError("Use at least 40 scale rows")

    token = _read_token()
    n_users = min(scale, 200) if template == "scale" else 5
    primary_docs = scale * 2
    other_docs = scale
    total_docs = primary_docs + other_docs
    start_dt = datetime(2026, 1, 1, tzinfo=timezone.utc)
    start_date = date(2026, 1, 1)

    with transaction.atomic():
        if User.objects.filter(username="reader0").exists():
            raise RuntimeError("Database already seeded")

        users = User.objects.bulk_create([
            User(
                username=f"reader{i}",
                password="!",
                is_active=True,
                is_staff=False,
                is_superuser=False,
                date_joined=start_dt,
            )
            for i in range(n_users)
        ])
        primary = users[0]

        perms = list(
            Permission.objects.filter(
                content_type__app_label="documents",
                codename__in=[
                    "view_document",
                    "view_tag",
                    "view_correspondent",
                    "view_documenttype",
                    "view_storagepath",
                ],
            )
        )
        primary.user_permissions.add(*perms)
        Token.objects.create(user=primary, key=token)

        correspondents = Correspondent.objects.bulk_create([
            Correspondent(name=f"corr-{i}", owner=primary, matching_algorithm=0)
            for i in range(5)
        ])
        doc_types = DocumentType.objects.bulk_create([
            DocumentType(name=f"type-{i}", owner=primary, matching_algorithm=0)
            for i in range(5)
        ])
        storage_paths = StoragePath.objects.bulk_create([
            StoragePath(name=f"path-{i}", path=f"docs/{i}", owner=primary, matching_algorithm=0)
            for i in range(5)
        ])
        tags = Tag.objects.bulk_create([
            Tag(
                name=name,
                is_inbox_tag=is_inbox,
                owner=primary,
                matching_algorithm=0,
            )
            for name, is_inbox in TAG_SPECS
        ])
        tag_by_name = {t.name: t for t in tags}

        docs = []
        for i in range(total_docs):
            is_primary = i < primary_docs
            owner = primary if is_primary else users[1 + (i - primary_docs) % (n_users - 1)]
            # Force tied created dates on the newest 200 primary documents.
            if is_primary:
                day_offset = min(i // 4, max(0, (primary_docs - 200) // 4))
            else:
                day_offset = i // 8
            created = start_date + timedelta(days=day_offset)
            added = start_dt + timedelta(seconds=i)
            checksum = hashlib.sha256(f"paperless-doc-{i}".encode()).hexdigest()
            docs.append(
                Document(
                    owner=owner,
                    correspondent=correspondents[i % len(correspondents)] if is_primary else None,
                    document_type=doc_types[i % len(doc_types)] if is_primary else None,
                    storage_path=storage_paths[i % len(storage_paths)] if is_primary else None,
                    title=f"Synthetic Document {i}",
                    content=f"Synthetic metadata record {i} for local PostgreSQL filter testing.",
                    mime_type="text/plain",
                    checksum=checksum,
                    page_count=1 + (i % 5),
                    created=created,
                    added=added,
                    original_filename=f"doc-{i}.txt",
                )
            )
        Document.objects.bulk_create(docs, batch_size=1000)

        through = Document.tags.through
        links = []
        for i in range(primary_docs):
            doc_id = docs[i].pk
            if i % 2 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["alpha"].pk))
            if i % 3 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["beta"].pk))
            if i % 5 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["gamma"].pk))
            if i % 7 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["delta"].pk))
            # Two inbox tags on the same document exercise InboxFilter join multiplication.
            if i % 20 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["inbox-a"].pk))
                links.append(through(document_id=doc_id, tag_id=tag_by_name["inbox-b"].pk))
            # Multiple grp-* tags on the same document exercise tags__name__icontains dedup.
            if i % 10 < 4:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["grp-0"].pk))
                links.append(through(document_id=doc_id, tag_id=tag_by_name["grp-1"].pk))
            if i % 10 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["grp-2"].pk))
        # Also attach primary's alpha tag to a few non-owned documents to verify isolation.
        shared_count = min(50, other_docs)
        for j in range(other_docs):
            doc_id = docs[primary_docs + j].pk
            if j % 5 == 0:
                links.append(through(document_id=doc_id, tag_id=tag_by_name["alpha"].pk))
        through.objects.bulk_create(links, batch_size=2000)

        # Grant explicit view_document permission on shared_count non-owned documents.
        doc_ct = ContentType.objects.get_for_model(Document)
        view_perm = Permission.objects.get(content_type=doc_ct, codename="view_document")
        UserObjectPermission.objects.bulk_create([
            UserObjectPermission(
                user=primary,
                permission=view_perm,
                content_type=doc_ct,
                object_pk=str(docs[primary_docs + j].pk),
            )
            for j in range(shared_count)
        ], batch_size=1000)

    with connection.cursor() as cur:
        cur.execute("ANALYZE")
    print(
        "Fixture:",
        f"users={User.objects.count()}",
        f"docs={Document.objects.count()}",
        f"tags={Tag.objects.count()}",
        f"tag_links={through.objects.count()}",
        f"tag_id_range={tags[0].pk}..{tags[-1].pk}",
    )


action = sys.argv[1]
if action == "migrate":
    call_command("migrate", interactive=False, verbosity=0)
elif action == "serve":
    call_command("runserver", "127.0.0.1:" + os.environ["PORT"], use_reloader=False)
elif action == "seed":
    seed()
else:
    raise SystemExit(f"Unknown action: {action}")
