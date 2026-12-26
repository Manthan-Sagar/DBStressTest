# dbcheck.init.md

schemaHash: `sha256:46806a4e6d93e97ef415bdb38afd8be6a68f5b8254f82448ff3aa971816d3bec`
postgresVersion: `16.16`

## Tables
### `endpoint_alerts_triggered`
- `endpoint_alert_trigger_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('endpoint_alerts_triggered_endpoint_alert_trigger_id_seq'::regclass))
- `endpoint_id`: `bigint` (NOT NULL)
- `configuration_checksum`: `text` (NOT NULL)
- `resolve_key`: `text` (NOT NULL)
- `number_of_successes_in_a_row`: `integer` (NOT NULL)
- FK `endpoint_id` -> `endpoints(endpoint_id)` ON DELETE CASCADE
- UNIQUE (`endpoint_id, configuration_checksum`)
- INDEX UNIQUE `endpoint_alerts_triggered_endpoint_id_configuration_checksu_key` (endpoint_id, configuration_checksum)

### `endpoint_events`
- `endpoint_event_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('endpoint_events_endpoint_event_id_seq'::regclass))
- `endpoint_id`: `bigint` (NOT NULL)
- `event_type`: `text` (NOT NULL)
- `event_timestamp`: `timestamp without time zone` (NOT NULL)
- FK `endpoint_id` -> `endpoints(endpoint_id)` ON DELETE CASCADE

### `endpoint_result_conditions`
- `endpoint_result_condition_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('endpoint_result_conditions_endpoint_result_condition_id_seq'::regclass))
- `endpoint_result_id`: `bigint` (NOT NULL)
- `condition`: `text` (NOT NULL)
- `success`: `boolean` (NOT NULL)
- FK `endpoint_result_id` -> `endpoint_results(endpoint_result_id)` ON DELETE CASCADE
- INDEX `idx_endpoint_result_conditions_endpoint_result_id` (endpoint_result_id)

### `endpoint_results`
- `endpoint_result_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('endpoint_results_endpoint_result_id_seq'::regclass))
- `endpoint_id`: `bigint` (NOT NULL)
- `success`: `boolean` (NOT NULL)
- `errors`: `text` (NOT NULL)
- `connected`: `boolean` (NOT NULL)
- `status`: `bigint` (NOT NULL)
- `dns_rcode`: `text` (NOT NULL)
- `certificate_expiration`: `bigint` (NOT NULL)
- `domain_expiration`: `bigint` (NOT NULL)
- `hostname`: `text` (NOT NULL)
- `ip`: `text` (NOT NULL)
- `duration`: `bigint` (NOT NULL)
- `timestamp`: `timestamp without time zone` (NOT NULL)
- `suite_result_id`: `bigint`
- FK `endpoint_id` -> `endpoints(endpoint_id)` ON DELETE CASCADE
- FK `suite_result_id` -> `suite_results(suite_result_id)` ON DELETE CASCADE
- INDEX `endpoint_results_suite_result_id_idx` (suite_result_id)
- INDEX `idx_endpoint_results_endpoint_id` (endpoint_id)

### `endpoint_uptimes`
- `endpoint_uptime_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('endpoint_uptimes_endpoint_uptime_id_seq'::regclass))
- `endpoint_id`: `bigint` (NOT NULL)
- `hour_unix_timestamp`: `bigint` (NOT NULL)
- `total_executions`: `bigint` (NOT NULL)
- `successful_executions`: `bigint` (NOT NULL)
- `total_response_time`: `bigint` (NOT NULL)
- FK `endpoint_id` -> `endpoints(endpoint_id)` ON DELETE CASCADE
- UNIQUE (`endpoint_id, hour_unix_timestamp`)
- INDEX UNIQUE `endpoint_uptimes_endpoint_id_hour_unix_timestamp_key` (endpoint_id, hour_unix_timestamp)

### `endpoints`
- `endpoint_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('endpoints_endpoint_id_seq'::regclass))
- `endpoint_key`: `text`
- `endpoint_name`: `text` (NOT NULL)
- `endpoint_group`: `text` (NOT NULL)
- UNIQUE (`endpoint_key`)
- UNIQUE (`endpoint_name, endpoint_group`)
- INDEX UNIQUE `endpoints_endpoint_key_key` (endpoint_key)
- INDEX UNIQUE `endpoints_endpoint_name_endpoint_group_key` (endpoint_name, endpoint_group)

### `suite_results`
- `suite_result_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('suite_results_suite_result_id_seq'::regclass))
- `suite_id`: `bigint` (NOT NULL)
- `success`: `boolean` (NOT NULL)
- `errors`: `text` (NOT NULL)
- `duration`: `bigint` (NOT NULL)
- `timestamp`: `timestamp without time zone` (NOT NULL)
- FK `suite_id` -> `suites(suite_id)` ON DELETE CASCADE
- INDEX `suite_results_suite_id_idx` (suite_id)

### `suites`
- `suite_id`: `bigint` (NOT NULL, PK, AUTO, DEFAULT nextval('suites_suite_id_seq'::regclass))
- `suite_key`: `text`
- `suite_name`: `text` (NOT NULL)
- `suite_group`: `text` (NOT NULL)
- UNIQUE (`suite_key`)
- UNIQUE (`suite_name, suite_group`)
- INDEX UNIQUE `suites_suite_key_key` (suite_key)
- INDEX UNIQUE `suites_suite_name_suite_group_key` (suite_name, suite_group)

## Schema Lints
- UNIQUE_NULLS_DISTINCT: `endpoints.endpoints_endpoint_key_key` (endpoint_key) allows duplicate NULLs on (endpoint_key)
- UNIQUE_NULLS_DISTINCT: `suites.suites_suite_key_key` (suite_key) allows duplicate NULLs on (suite_key)
- UNINDEXED_FK: `endpoint_events` (endpoint_id) -> `endpoints` (endpoint_id)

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
