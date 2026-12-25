"""Start Miniflux only on the disposable dbcheck database and loopback port."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg

env = os.environ.copy()
if env["PGHOST"] != "127.0.0.1" or not env["PGDATABASE"].startswith(("dbcheck_tpl_", "dbcheck_tmp_")):
    raise RuntimeError("Expected a disposable local database")
dsn = env["DATABASE_URL"] + "?sslmode=disable"
port = env.pop("PORT", "8080")
env.update(DATABASE_URL=dsn, DISABLE_SCHEDULER_SERVICE="1",
           LISTEN_ADDR="127.0.0.1:" + port, BASE_URL="http://127.0.0.1:" + port)
action = sys.argv[1]
if action in ("migrate", "serve"):
    args = [str(Path.cwd() / ".dbcheck/miniflux.exe")]
    if action == "migrate":
        args.append("-migrate")
    sys.exit(subprocess.call(args, env=env))
if action != "seed" or env["PGDATABASE"] != "dbcheck_tpl_scale":
    raise RuntimeError("Only the scale template is supported")

token = json.loads(Path("dbcheck.flows.json").read_text())["flows"][0]["steps"][0]["headers"]["X-Auth-Token"]
n = int(env["DBCHECK_SCALE_ROWS"])
if n < 100:
    raise ValueError("Use at least 100 readers")
with psycopg.connect(dsn) as db:
    db.execute("INSERT INTO users(username) SELECT 'reader-'||i FROM generate_series(1,%s) i", (n,))
    db.execute("INSERT INTO api_keys(user_id,token_hash,description) VALUES(1,%s,'local')",
               (hashlib.sha256(token.encode()).digest(),))
    db.execute("INSERT INTO categories(user_id,title) SELECT id, 'Reading' FROM users ORDER BY id")
    db.execute("""
        INSERT INTO feeds(user_id,category_id,title,feed_url,site_url)
        SELECT user_id,id,'Feed '||id,'https://example.invalid/rss/'||id,'https://example.invalid'
        FROM categories ORDER BY id
    """)
    db.execute("""
        INSERT INTO entries(user_id,feed_id,hash,published_at,title,url,author,content,status,
                            changed_at,document_vectors)
        SELECT owner,owner,md5(i::text),
               '2026-01-01'::timestamptz + (CASE WHEN owner=1 THEN least(i, %s) ELSE i END) * interval '1 second',
               'Story '||i, 'https://example.invalid/story/'||i, 'Author '||(i %% 40),
               repeat('Local article content for reader testing. ',12),
               CASE WHEN i %% 20=0 THEN 'unread' ELSE 'read' END::entry_status, now(),
               setweight(to_tsvector('Story '||i),'A') ||
               setweight(to_tsvector(repeat('Local article content for reader testing. ',12)),'B')
        FROM (SELECT i, CASE WHEN i<=%s THEN 1 ELSE 2+((i-1) %% (%s-1)) END AS owner
              FROM generate_series(1,%s) i) rows ORDER BY i
    """, (n*10-199, n*10, n, n*30))
    db.execute("""
        INSERT INTO enclosures(user_id,entry_id,url,size,mime_type)
        SELECT user_id,id,'https://example.invalid/audio/'||id,512,'audio/mpeg'
        FROM entries WHERE id % 3 = 0
    """)
