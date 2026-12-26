CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    deleted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS item_tags (
    item_id INTEGER NOT NULL REFERENCES items(id),
    tag_id INTEGER NOT NULL REFERENCES tags(id),
    PRIMARY KEY (item_id, tag_id)
);

CREATE TABLE IF NOT EXISTS item_notes (
    id SERIAL PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id),
    body TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coupon_redemptions (
    id SERIAL PRIMARY KEY,
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS coupon_redemptions_safe (
    id SERIAL PRIMARY KEY,
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    UNIQUE (code, user_id)
);

CREATE TABLE IF NOT EXISTS wallets (
    id INTEGER PRIMARY KEY,
    balance INTEGER NOT NULL
);

INSERT INTO tags (id, name) VALUES (1, 'alpha'), (2, 'beta'), (3, 'gamma')
ON CONFLICT DO NOTHING;

INSERT INTO items (id, title, deleted_at, created_at)
SELECT
    i,
    'Item ' || i,
    CASE WHEN i % 25 = 0 THEN '2026-06-01T00:00:00Z'::timestamptz ELSE NULL END,
    '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second')
FROM generate_series(1, 500) AS i
ON CONFLICT DO NOTHING;

INSERT INTO item_tags (item_id, tag_id)
SELECT i.id, t.tid
FROM items i
CROSS JOIN LATERAL (VALUES (1, i.id % 2 = 0), (2, i.id % 3 = 0), (3, i.id % 5 = 0)) AS t(tid, hit)
WHERE t.hit
ON CONFLICT DO NOTHING;

INSERT INTO item_notes (item_id, body)
SELECT i, 'note for ' || i FROM generate_series(1, 500) AS i;

INSERT INTO wallets (id, balance) VALUES (1, 10000), (2, 10000)
ON CONFLICT DO NOTHING;
