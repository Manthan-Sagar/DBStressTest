# dbcheck.init.md

schemaHash: `sha256:eca3829be5c50a1826a389d3de8ee70ef9bb1910a81d24ee68b08af946230c3f`
postgresVersion: `16.16`

## Tables
### `aliases`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('aliases_id_seq'::regclass))
- `type`: `smallint` (NOT NULL)
- `user_id`: `text` (NOT NULL)
- `key`: `text` (NOT NULL)
- `value`: `text` (NOT NULL)
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_alias_type_key` (type, key)
- INDEX `idx_alias_user` (user_id)

### `api_keys`
- `api_key`: `text` (NOT NULL, PK)
- `user_id`: `text` (NOT NULL)
- `read_only`: `boolean` (DEFAULT false)
- `label`: `character varying(64)`
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_api_key_user` (user_id)

### `diagnostics`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('diagnostics_id_seq'::regclass))
- `platform`: `text`
- `architecture`: `text`
- `plugin`: `text`
- `cli_version`: `text`
- `logs`: `text`
- `stack_trace`: `text`

### `durations`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('durations_id_seq'::regclass))
- `user_id`: `text` (NOT NULL)
- `time`: `timestamp without time zone` (NOT NULL)
- `duration`: `bigint` (NOT NULL)
- `project`: `text`
- `language`: `text`
- `editor`: `text`
- `operating_system`: `text`
- `machine`: `text`
- `category`: `text`
- `ai_model`: `text`
- `branch`: `text`
- `entity`: `text`
- `extension`: `text`
- `num_heartbeats`: `bigint`
- `group_hash`: `character varying(17)`
- `timeout`: `bigint` (NOT NULL, DEFAULT '600000000000'::bigint)
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_time_duration_user` (user_id, time)

### `heartbeats`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('heartbeats_id_seq'::regclass))
- `user_id`: `text` (NOT NULL)
- `entity`: `text` (NOT NULL)
- `type`: `character varying(255)`
- `category`: `character varying(255)`
- `project`: `text`
- `branch`: `text`
- `language`: `text`
- `is_write`: `boolean`
- `editor`: `text`
- `ai_model`: `text`
- `operating_system`: `text`
- `machine`: `text`
- `user_agent`: `character varying(255)`
- `time`: `timestamp(3) without time zone` (NOT NULL)
- `hash`: `character varying(17)`
- `origin`: `character varying(255)`
- `origin_id`: `character varying(255)`
- `created_at`: `timestamp(3) without time zone` (NOT NULL)
- `lines`: `bigint`
- `line_no`: `bigint`
- `cursor_pos`: `bigint`
- `line_deletions`: `bigint`
- `line_additions`: `bigint`
- `project_root_count`: `bigint`
- `ai_line_changes`: `bigint`
- `ai_session`: `text`
- `ai_input_tokens`: `bigint`
- `ai_output_tokens`: `bigint`
- `ai_cached_input_tokens`: `bigint`
- `a_iprompt_length`: `bigint`
- `human_line_changes`: `bigint`
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_ai_model` (ai_model)
- INDEX `idx_branch` (branch)
- INDEX `idx_editor` (editor)
- INDEX UNIQUE `idx_heartbeats_hash` (hash)
- INDEX `idx_language` (language)
- INDEX `idx_machine` (machine)
- INDEX `idx_operating_system` (operating_system)
- INDEX `idx_time` (time)
- INDEX `idx_time_user_project_lang` (user_id, time, project, language)
- INDEX `idx_user_project_time` (user_id, project, time)

### `key_string_values`
- `key`: `text` (NOT NULL, PK)
- `value`: `text`

### `language_mappings`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('language_mappings_id_seq'::regclass))
- `user_id`: `text` (NOT NULL)
- `extension`: `character varying(16)`
- `language`: `character varying(64)`
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX UNIQUE `idx_language_mapping_composite` (user_id, extension)
- INDEX `idx_language_mapping_user` (user_id)

### `leaderboard_items`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('leaderboard_items_id_seq'::regclass))
- `user_id`: `text` (NOT NULL)
- `interval`: `character varying(32)` (NOT NULL)
- `by`: `smallint`
- `total`: `bigint` (NOT NULL)
- `key`: `character varying(255)`
- `created_at`: `timestamp without time zone`
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_leaderboard_combined` (interval, by)
- INDEX `idx_leaderboard_user` (user_id)

### `project_labels`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('project_labels_id_seq'::regclass))
- `user_id`: `text` (NOT NULL)
- `project_key`: `text`
- `label`: `character varying(64)`
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_project_label_user` (user_id)

### `summaries`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('summaries_id_seq'::regclass))
- `user_id`: `text` (NOT NULL)
- `from_time`: `timestamp without time zone` (NOT NULL)
- `to_time`: `timestamp without time zone` (NOT NULL)
- `num_heartbeats`: `bigint`
- FK `user_id` -> `users(id)` ON DELETE CASCADE
- INDEX `idx_time_summary_user` (user_id, from_time, to_time)

### `summary_items`
- `id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('summary_items_id_seq'::regclass))
- `summary_id`: `bigint`
- `type`: `smallint`
- `key`: `character varying(255)`
- `total`: `bigint`
- FK `summary_id` -> `summaries(id)` ON DELETE CASCADE
- INDEX `idx_summary_item_summary` (summary_id)
- INDEX `idx_type` (type)

### `users`
- `id`: `text` (NOT NULL, PK)
- `api_key`: `text`
- `email`: `character varying(255)` (DEFAULT NULL::character varying)
- `location`: `text`
- `start_of_week`: `bigint` (DEFAULT 1)
- `password`: `text`
- `created_at`: `timestamp without time zone`
- `last_logged_in_at`: `timestamp without time zone`
- `share_data_max_days`: `bigint`
- `share_editors`: `boolean` (DEFAULT false)
- `share_languages`: `boolean` (DEFAULT false)
- `share_projects`: `boolean` (DEFAULT false)
- `share_oss`: `boolean` (DEFAULT false)
- `share_machines`: `boolean` (DEFAULT false)
- `share_labels`: `boolean` (DEFAULT false)
- `share_activity_chart`: `boolean` (DEFAULT false)
- `is_admin`: `boolean` (DEFAULT false)
- `has_data`: `boolean` (DEFAULT false)
- `wakatime_api_key`: `text`
- `wakatime_api_url`: `text`
- `wakatime_access_token`: `text`
- `wakatime_refresh_token`: `text`
- `reset_token`: `text`
- `unsubscribe_token`: `text`
- `reports_weekly`: `boolean` (DEFAULT false)
- `public_leaderboard`: `boolean` (DEFAULT false)
- `subscribed_until`: `timestamp without time zone`
- `subscription_renewal`: `timestamp without time zone`
- `stripe_customer_id`: `text`
- `invited_by`: `text`
- `exclude_unknown_projects`: `boolean`
- `heartbeats_timeout_sec`: `bigint` (DEFAULT 600)
- `readme_stats_base_url`: `text` (DEFAULT ''::text)
- `auth_type`: `character varying(255)` (DEFAULT 'local'::character varying)
- `sub`: `character varying(255)` (DEFAULT NULL::character varying)
- `webauthn_id`: `character varying(255)`
- UNIQUE (`api_key`)
- INDEX UNIQUE `idx_oidc` (auth_type, sub)
- INDEX UNIQUE `idx_user_email` (email)
- INDEX UNIQUE `uni_users_api_key` (api_key)

### `webauthn_credentials`
- `user_id`: `text`
- `id`: `text` (NOT NULL, PK)
- `created_at`: `timestamp with time zone`
- `last_used_at`: `timestamp with time zone`
- `name`: `text` (NOT NULL)
- `public_key`: `bytea` (NOT NULL)
- `attestation_type`: `text`
- `transport`: `text`
- `flags`: `bigint`
- `authenticator`: `text`
- `attestation`: `text`
- FK `user_id` -> `users(id)` ON DELETE NO ACTION
- INDEX `idx_webauthn_credentials_user_id` (user_id)

## Schema Lints
- UNIQUE_NULLS_DISTINCT: `heartbeats.idx_heartbeats_hash` (hash) allows duplicate NULLs on (hash)
- UNIQUE_NULLS_DISTINCT: `language_mappings.idx_language_mapping_composite` (user_id, extension) allows duplicate NULLs on (extension)
- UNIQUE_NULLS_DISTINCT: `users.idx_oidc` (auth_type, sub) allows duplicate NULLs on (auth_type, sub)
- UNIQUE_NULLS_DISTINCT: `users.idx_user_email` (email) allows duplicate NULLs on (email)
- UNIQUE_NULLS_DISTINCT: `users.uni_users_api_key` (api_key) allows duplicate NULLs on (api_key)

## Discovered HTTP Routes
- (no routes detected automatically)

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
