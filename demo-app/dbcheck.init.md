# dbcheck.init.md

schemaHash: `sha256:667362428583d6effc74f85f11bf5be9a68641ecdfeaead984455de653a076d9`
postgresVersion: `16.16`

## Tables
### `jobs`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('jobs_id_seq'::regclass))
- `kind`: `text` (NOT NULL)
- `status`: `text` (NOT NULL)
- `payload`: `jsonb` (NOT NULL, DEFAULT '{}'::jsonb)
- `created_at`: `timestamp with time zone` (NOT NULL, DEFAULT now())
- CHECK ((status = ANY (ARRAY['queued'::text, 'running'::text, 'done'::text, 'failed'::text])))

### `order_items`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('order_items_id_seq'::regclass))
- `order_id`: `bigint` (NOT NULL)
- `sku`: `text` (NOT NULL)
- `quantity`: `integer` (NOT NULL)
- `unit_price`: `numeric(12,2)` (NOT NULL)
- FK `order_id` -> `orders(id)` ON DELETE CASCADE
- CHECK ((quantity > 0))
- INDEX `idx_order_items_order_id` (order_id)

### `orders`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('orders_id_seq'::regclass))
- `user_id`: `bigint` (NOT NULL)
- `status`: `text` (NOT NULL)
- `total_amount`: `numeric(14,2)` (NOT NULL)
- `promo_code`: `text`
- `created_at`: `timestamp with time zone` (NOT NULL, DEFAULT now())
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- CHECK ((status = ANY (ARRAY['pending'::text, 'paid'::text, 'cancelled'::text, 'refunded'::text])))

### `orgs`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('orgs_id_seq'::regclass))
- `name`: `text` (NOT NULL)
- `owner_id`: `bigint`
- FK `owner_id` -> `users(id)` ON DELETE SET NULL

### `promo_codes`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('promo_codes_id_seq'::regclass))
- `code`: `text` (NOT NULL)
- `discount_pct`: `integer` (NOT NULL)
- `active`: `boolean` (NOT NULL, DEFAULT true)
- UNIQUE (`code`)
- CHECK (((discount_pct >= 0) AND (discount_pct <= 100)))
- INDEX UNIQUE `promo_codes_code_key` (code)

### `users`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('users_id_seq'::regclass))
- `email`: `text` (NOT NULL)
- `name`: `text` (NOT NULL)
- `role`: `text` (NOT NULL, DEFAULT 'customer'::text)
- `primary_org_id`: `bigint`
- `referred_by_id`: `bigint`
- `created_at`: `timestamp with time zone` (NOT NULL, DEFAULT now())
- FK `primary_org_id` -> `orgs(id)` ON DELETE SET NULL
- FK `referred_by_id` -> `users(id)` ON DELETE SET NULL
- UNIQUE (`email`)
- INDEX UNIQUE `users_email_key` (email)

### `wallet_ledger`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('wallet_ledger_id_seq'::regclass))
- `wallet_id`: `bigint` (NOT NULL)
- `kind`: `text` (NOT NULL)
- `amount`: `numeric(14,2)` (NOT NULL)
- `created_at`: `timestamp with time zone` (NOT NULL, DEFAULT now())
- FK `wallet_id` -> `wallets(id)` ON DELETE CASCADE
- CHECK ((amount > (0)::numeric))
- CHECK ((kind = ANY (ARRAY['deposit'::text, 'withdraw'::text, 'transfer_in'::text, 'transfer_out'::text])))

### `wallets`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('wallets_id_seq'::regclass))
- `user_id`: `bigint` (NOT NULL)
- `balance`: `numeric(14,2)` (NOT NULL, DEFAULT 0.00)
- `updated_at`: `timestamp with time zone` (NOT NULL, DEFAULT now())
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- UNIQUE (`user_id`)
- INDEX UNIQUE `wallets_user_id_key` (user_id)

## Schema Lints
- UNINDEXED_FK: `orders` (user_id) -> `users` (id)
- UNINDEXED_FK: `orgs` (owner_id) -> `users` (id)
- UNINDEXED_FK: `users` (primary_org_id) -> `orgs` (id)
- UNINDEXED_FK: `users` (referred_by_id) -> `users` (id)
- UNINDEXED_FK: `wallet_ledger` (wallet_id) -> `wallets` (id)

## Discovered HTTP Routes
- `GET /api/orders` (`app.py:189`)
- `POST /api/orders` (`app.py:250`)
- `GET /api/orders/search` (`app.py:227`)
- `POST /api/users` (`app.py:57`)
- `DELETE /api/users/{user_id}` (`app.py:296`)
- `GET /api/users/{user_id}` (`app.py:82`)
- `POST /api/wallets/transfer` (`app.py:161`)
- `GET /api/wallets/{wallet_id}` (`app.py:93`)
- `POST /api/wallets/{wallet_id}/deposit` (`app.py:104`)
- `POST /api/wallets/{wallet_id}/withdraw` (`app.py:130`)
- `GET /health` (`app.py:48`)

## Checklist for `dbcheck.flows.json`
- Copy `schemaHash` above verbatim into `dbcheck.flows.json`.
- Cover every table and route listed above (or note why a route is excluded).
- Add `invariants` SQL checks for balance, ledger conservation, stock, or status rules.
- Attach `attack` modes where relevant: `same_key_burst`, `deadlock_pair`, `dual_limit`, `explain_probe`, `boundary`, `cascade_delete`, `pool_leak`.
- For a burst invariant use "expect":"${accepted}" to match successful writes, or "${concurrency}" for all workers. Set workerVars to one dictionary per worker for distinct inputs. Use invariantClass="invariant_violation" for business rules other than lost updates.
- For dual_limit set resultsPath to the returned array (e.g. "items", "data.results" or "$"). Both probes must return a positive and increasing number of items. For POST/PUT/PATCH endpoints reading the limit from JSON, set limitBodyPath (e.g. "limit" or "variables.first").
- For stable offset lists with unique IDs use `"attack":{"mode":"pagination","resultsPath":"results","identity":"id","pageSize":10,"maxPages":3}`. Set limitParam and offsetParam for other parameter names. For scalar cursors use cursorParam and cursorPath (or cursorBodyPath + limitBodyPath on POST/GraphQL). For numbered pages use pageParam (or pageBodyPath on POST). Enable uniqueIds only if each entity may occur once, including within a page. Optionally set totalPath + totalSql to verify API totals and expectedIdsSql to verify ordered completeness (catching cursor skips and soft-delete leaks).
- Verify routes and authentication against the app. Static discovery can miss dynamic registrations.
- For migration-created data, configure seed.customSeedCommand to populate the managed template instead of generic COPY. The command must handle each requested DBCHECK_TEMPLATE (scale or boundary).
