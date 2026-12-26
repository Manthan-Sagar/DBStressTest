# dbcheck.init.md

schemaHash: `sha256:853df2b97a7581946d4baad06c93e66f127def5d8e676a2bbfe6794b905995de`
postgresVersion: `16.16`

## Tables
### `directus_access`
- `id`: `uuid` (NOT NULL, PK)
- `role`: `uuid`
- `user`: `uuid`
- `policy`: `uuid` (NOT NULL)
- `sort`: `integer`
- FK `policy` -> `directus_policies(id)` ON DELETE CASCADE
- FK `role` -> `directus_roles(id)` ON DELETE CASCADE
- FK `user` -> `directus_users(id)` ON DELETE CASCADE

### `directus_activity`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_activity_id_seq'::regclass))
- `action`: `character varying(45)` (NOT NULL)
- `user`: `uuid`
- `timestamp`: `timestamp with time zone` (NOT NULL, DEFAULT CURRENT_TIMESTAMP)
- `ip`: `character varying(50)`
- `user_agent`: `text`
- `collection`: `character varying(64)` (NOT NULL)
- `item`: `character varying(255)` (NOT NULL)
- `origin`: `character varying(255)`
- INDEX `directus_activity_timestamp_index` (timestamp)

### `directus_collections`
- `collection`: `character varying(64)` (NOT NULL, PK)
- `icon`: `character varying(64)`
- `note`: `text`
- `display_template`: `character varying(255)`
- `hidden`: `boolean` (NOT NULL, DEFAULT false)
- `singleton`: `boolean` (NOT NULL, DEFAULT false)
- `translations`: `json`
- `archive_field`: `character varying(64)`
- `archive_app_filter`: `boolean` (NOT NULL, DEFAULT true)
- `archive_value`: `character varying(255)`
- `unarchive_value`: `character varying(255)`
- `sort_field`: `character varying(64)`
- `accountability`: `character varying(255)` (DEFAULT 'all'::character varying)
- `color`: `character varying(255)`
- `item_duplication_fields`: `json`
- `sort`: `integer`
- `group`: `character varying(64)`
- `collapse`: `character varying(255)` (NOT NULL, DEFAULT 'open'::character varying)
- `preview_url`: `character varying(255)`
- `versioning`: `boolean` (NOT NULL, DEFAULT false)
- `status`: `character varying(255)` (NOT NULL, DEFAULT 'active'::character varying)
- `autosave_revision_interval`: `real`
- FK `group` -> `directus_collections(collection)` ON DELETE NO ACTION

### `directus_comments`
- `id`: `uuid` (NOT NULL, PK)
- `collection`: `character varying(64)` (NOT NULL)
- `item`: `character varying(255)` (NOT NULL)
- `comment`: `text` (NOT NULL)
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `date_updated`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `user_updated`: `uuid`
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL
- FK `user_updated` -> `directus_users(id)` ON DELETE NO ACTION

### `directus_dashboards`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(255)` (NOT NULL)
- `icon`: `character varying(64)` (NOT NULL, DEFAULT 'dashboard'::character varying)
- `note`: `text`
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `color`: `character varying(255)`
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL

### `directus_deployment_projects`
- `id`: `uuid` (NOT NULL, PK)
- `deployment`: `uuid` (NOT NULL)
- `external_id`: `character varying(255)` (NOT NULL)
- `name`: `character varying(255)` (NOT NULL)
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `url`: `character varying(255)`
- `framework`: `character varying(255)`
- `deployable`: `boolean` (NOT NULL, DEFAULT true)
- FK `deployment` -> `directus_deployments(id)` ON DELETE CASCADE
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL
- UNIQUE (`deployment, external_id`)
- INDEX UNIQUE `directus_deployment_projects_deployment_external_id_unique` (deployment, external_id)

### `directus_deployment_runs`
- `id`: `uuid` (NOT NULL, PK)
- `project`: `uuid` (NOT NULL)
- `external_id`: `character varying(255)` (NOT NULL)
- `target`: `character varying(255)` (NOT NULL)
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `status`: `character varying(255)`
- `url`: `character varying(255)`
- `started_at`: `timestamp with time zone`
- `completed_at`: `timestamp with time zone`
- FK `project` -> `directus_deployment_projects(id)` ON DELETE CASCADE
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL

### `directus_deployments`
- `id`: `uuid` (NOT NULL, PK)
- `provider`: `character varying(255)` (NOT NULL)
- `credentials`: `text`
- `options`: `text`
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `webhook_ids`: `json`
- `webhook_secret`: `character varying(255)`
- `last_synced_at`: `timestamp with time zone`
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL
- UNIQUE (`provider`)
- INDEX UNIQUE `directus_deployments_provider_unique` (provider)

### `directus_extensions`
- `enabled`: `boolean` (NOT NULL, DEFAULT true)
- `id`: `uuid` (NOT NULL, PK)
- `folder`: `character varying(255)` (NOT NULL)
- `source`: `character varying(255)` (NOT NULL)
- `bundle`: `uuid`

### `directus_fields`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_fields_id_seq'::regclass))
- `collection`: `character varying(64)` (NOT NULL)
- `field`: `character varying(64)` (NOT NULL)
- `special`: `character varying(64)`
- `interface`: `character varying(64)`
- `options`: `json`
- `display`: `character varying(64)`
- `display_options`: `json`
- `readonly`: `boolean` (NOT NULL, DEFAULT false)
- `hidden`: `boolean` (NOT NULL, DEFAULT false)
- `sort`: `integer`
- `width`: `character varying(30)` (DEFAULT 'full'::character varying)
- `translations`: `json`
- `note`: `text`
- `conditions`: `json`
- `required`: `boolean` (DEFAULT false)
- `group`: `character varying(64)`
- `validation`: `json`
- `validation_message`: `text`
- `searchable`: `boolean` (NOT NULL, DEFAULT true)

### `directus_files`
- `id`: `uuid` (NOT NULL, PK)
- `storage`: `character varying(255)` (NOT NULL)
- `filename_disk`: `character varying(255)`
- `filename_download`: `character varying(255)` (NOT NULL)
- `title`: `character varying(255)`
- `type`: `character varying(255)`
- `folder`: `uuid`
- `uploaded_by`: `uuid`
- `created_on`: `timestamp with time zone` (NOT NULL, DEFAULT CURRENT_TIMESTAMP)
- `modified_by`: `uuid`
- `modified_on`: `timestamp with time zone` (NOT NULL, DEFAULT CURRENT_TIMESTAMP)
- `charset`: `character varying(50)`
- `filesize`: `bigint`
- `width`: `integer`
- `height`: `integer`
- `duration`: `integer`
- `embed`: `character varying(200)`
- `description`: `text`
- `location`: `text`
- `tags`: `text`
- `metadata`: `json`
- `focal_point_x`: `integer`
- `focal_point_y`: `integer`
- `tus_id`: `character varying(64)`
- `tus_data`: `json`
- `uploaded_on`: `timestamp with time zone`
- FK `folder` -> `directus_folders(id)` ON DELETE SET NULL
- FK `modified_by` -> `directus_users(id)` ON DELETE NO ACTION
- FK `uploaded_by` -> `directus_users(id)` ON DELETE NO ACTION

### `directus_flows`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(255)` (NOT NULL)
- `icon`: `character varying(64)`
- `color`: `character varying(255)`
- `description`: `text`
- `status`: `character varying(255)` (NOT NULL, DEFAULT 'active'::character varying)
- `trigger`: `character varying(255)`
- `accountability`: `character varying(255)` (DEFAULT 'all'::character varying)
- `options`: `json`
- `operation`: `uuid`
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `folder`: `uuid`
- FK `folder` -> `directus_folders(id)` ON DELETE SET NULL
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL
- UNIQUE (`operation`)
- INDEX UNIQUE `directus_flows_operation_unique` (operation)

### `directus_folders`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(255)` (NOT NULL)
- `parent`: `uuid`
- `type`: `character varying(255)` (NOT NULL, DEFAULT 'files'::character varying)
- FK `parent` -> `directus_folders(id)` ON DELETE NO ACTION

### `directus_migrations`
- `version`: `character varying(255)` (NOT NULL, PK)
- `name`: `character varying(255)` (NOT NULL)
- `timestamp`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)

### `directus_notifications`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_notifications_id_seq'::regclass))
- `timestamp`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `status`: `character varying(255)` (DEFAULT 'inbox'::character varying)
- `recipient`: `uuid` (NOT NULL)
- `sender`: `uuid`
- `subject`: `character varying(255)` (NOT NULL)
- `message`: `text`
- `collection`: `character varying(64)`
- `item`: `character varying(255)`
- FK `recipient` -> `directus_users(id)` ON DELETE CASCADE
- FK `sender` -> `directus_users(id)` ON DELETE NO ACTION

### `directus_oauth_clients`
- `client_id`: `character varying(255)` (NOT NULL, PK)
- `client_name`: `character varying(200)` (NOT NULL)
- `redirect_uris`: `json` (NOT NULL)
- `grant_types`: `json` (NOT NULL)
- `token_endpoint_auth_method`: `character varying(255)` (NOT NULL, DEFAULT 'none'::character varying)
- `client_secret_hash`: `character varying(64)`
- `registration_type`: `character varying(10)` (NOT NULL, DEFAULT 'dcr'::character varying)
- `client_uri`: `text`
- `logo_uri`: `text`
- `tos_uri`: `text`
- `policy_uri`: `text`
- `metadata_fetched_at`: `timestamp with time zone`
- `metadata_expires_at`: `timestamp with time zone`
- `metadata_etag`: `character varying(255)`
- `date_created`: `timestamp with time zone` (NOT NULL, DEFAULT CURRENT_TIMESTAMP)
- INDEX `directus_oauth_clients_date_created_index` (date_created)

### `directus_oauth_codes`
- `id`: `uuid` (NOT NULL, PK)
- `code_hash`: `character varying(64)` (NOT NULL)
- `client`: `character varying(255)` (NOT NULL)
- `user`: `uuid` (NOT NULL)
- `redirect_uri`: `character varying(255)` (NOT NULL)
- `resource`: `character varying(255)` (NOT NULL)
- `code_challenge`: `character varying(128)` (NOT NULL)
- `code_challenge_method`: `character varying(10)` (NOT NULL)
- `scope`: `character varying(255)`
- `expires_at`: `timestamp with time zone` (NOT NULL)
- `used_at`: `timestamp with time zone`
- FK `client` -> `directus_oauth_clients(client_id)` ON DELETE CASCADE
- FK `user` -> `directus_users(id)` ON DELETE CASCADE
- UNIQUE (`code_hash`)
- INDEX UNIQUE `directus_oauth_codes_code_hash_unique` (code_hash)
- INDEX `directus_oauth_codes_expires_at_index` (expires_at)
- INDEX `directus_oauth_codes_used_at_index` (used_at)

### `directus_oauth_consents`
- `id`: `uuid` (NOT NULL, PK)
- `user`: `uuid` (NOT NULL)
- `client`: `character varying(255)` (NOT NULL)
- `redirect_uri`: `character varying(255)` (NOT NULL)
- `scope`: `character varying(255)`
- `date_created`: `timestamp with time zone` (NOT NULL)
- `date_updated`: `timestamp with time zone` (NOT NULL)
- FK `client` -> `directus_oauth_clients(client_id)` ON DELETE CASCADE
- FK `user` -> `directus_users(id)` ON DELETE CASCADE
- UNIQUE (`user, client, redirect_uri`)
- INDEX `directus_oauth_consents_client_index` (client)
- INDEX UNIQUE `directus_oauth_consents_user_client_redirect_uri_unique` (user, client, redirect_uri)

### `directus_oauth_tokens`
- `id`: `uuid` (NOT NULL, PK)
- `client`: `character varying(255)` (NOT NULL)
- `user`: `uuid` (NOT NULL)
- `session`: `character varying(64)` (NOT NULL)
- `previous_session`: `character varying(64)`
- `resource`: `character varying(255)` (NOT NULL)
- `code_hash`: `character varying(64)` (NOT NULL)
- `scope`: `character varying(255)`
- `expires_at`: `timestamp with time zone` (NOT NULL)
- `date_created`: `timestamp with time zone` (NOT NULL)
- FK `client` -> `directus_oauth_clients(client_id)` ON DELETE CASCADE
- FK `user` -> `directus_users(id)` ON DELETE CASCADE
- UNIQUE (`client, user`)
- INDEX UNIQUE `directus_oauth_tokens_client_user_unique` (client, user)
- INDEX `directus_oauth_tokens_code_hash_index` (code_hash)
- INDEX `directus_oauth_tokens_expires_at_index` (expires_at)
- INDEX `directus_oauth_tokens_previous_session_index` (previous_session)
- INDEX `directus_oauth_tokens_session_index` (session)

### `directus_operations`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(255)`
- `key`: `character varying(255)` (NOT NULL)
- `type`: `character varying(255)` (NOT NULL)
- `position_x`: `integer` (NOT NULL)
- `position_y`: `integer` (NOT NULL)
- `options`: `json`
- `resolve`: `uuid`
- `reject`: `uuid`
- `flow`: `uuid` (NOT NULL)
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- FK `flow` -> `directus_flows(id)` ON DELETE CASCADE
- FK `reject` -> `directus_operations(id)` ON DELETE NO ACTION
- FK `resolve` -> `directus_operations(id)` ON DELETE NO ACTION
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL
- UNIQUE (`reject`)
- UNIQUE (`resolve`)
- INDEX UNIQUE `directus_operations_reject_unique` (reject)
- INDEX UNIQUE `directus_operations_resolve_unique` (resolve)

### `directus_panels`
- `id`: `uuid` (NOT NULL, PK)
- `dashboard`: `uuid` (NOT NULL)
- `name`: `character varying(255)`
- `icon`: `character varying(64)` (DEFAULT NULL::character varying)
- `color`: `character varying(10)`
- `show_header`: `boolean` (NOT NULL, DEFAULT false)
- `note`: `text`
- `type`: `character varying(255)` (NOT NULL)
- `position_x`: `integer` (NOT NULL)
- `position_y`: `integer` (NOT NULL)
- `width`: `integer` (NOT NULL)
- `height`: `integer` (NOT NULL)
- `options`: `json`
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- FK `dashboard` -> `directus_dashboards(id)` ON DELETE CASCADE
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL

### `directus_permissions`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_permissions_id_seq'::regclass))
- `collection`: `character varying(64)` (NOT NULL)
- `action`: `character varying(10)` (NOT NULL)
- `permissions`: `json`
- `validation`: `json`
- `presets`: `json`
- `fields`: `text`
- `policy`: `uuid` (NOT NULL)
- FK `policy` -> `directus_policies(id)` ON DELETE CASCADE

### `directus_policies`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(100)` (NOT NULL)
- `icon`: `character varying(64)` (NOT NULL, DEFAULT 'badge'::character varying)
- `description`: `text`
- `ip_access`: `text`
- `enforce_tfa`: `boolean` (NOT NULL, DEFAULT false)
- `admin_access`: `boolean` (NOT NULL, DEFAULT false)
- `app_access`: `boolean` (NOT NULL, DEFAULT false)

### `directus_presets`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_presets_id_seq'::regclass))
- `bookmark`: `character varying(255)`
- `user`: `uuid`
- `role`: `uuid`
- `collection`: `character varying(64)`
- `search`: `character varying(100)`
- `layout`: `character varying(100)` (DEFAULT 'tabular'::character varying)
- `layout_query`: `json`
- `layout_options`: `json`
- `refresh_interval`: `integer`
- `filter`: `json`
- `icon`: `character varying(64)` (DEFAULT 'bookmark'::character varying)
- `color`: `character varying(255)`
- FK `role` -> `directus_roles(id)` ON DELETE CASCADE
- FK `user` -> `directus_users(id)` ON DELETE CASCADE

### `directus_relations`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_relations_id_seq'::regclass))
- `many_collection`: `character varying(64)` (NOT NULL)
- `many_field`: `character varying(64)` (NOT NULL)
- `one_collection`: `character varying(64)`
- `one_field`: `character varying(64)`
- `one_collection_field`: `character varying(64)`
- `one_allowed_collections`: `text`
- `junction_field`: `character varying(64)`
- `sort_field`: `character varying(64)`
- `one_deselect_action`: `character varying(255)` (NOT NULL, DEFAULT 'nullify'::character varying)

### `directus_revisions`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_revisions_id_seq'::regclass))
- `activity`: `integer` (NOT NULL)
- `collection`: `character varying(64)` (NOT NULL)
- `item`: `character varying(255)` (NOT NULL)
- `data`: `json`
- `delta`: `json`
- `parent`: `integer`
- `version`: `uuid`
- FK `activity` -> `directus_activity(id)` ON DELETE CASCADE
- FK `parent` -> `directus_revisions(id)` ON DELETE NO ACTION
- FK `version` -> `directus_versions(id)` ON DELETE CASCADE
- INDEX `directus_revisions_activity_index` (activity)
- INDEX `directus_revisions_parent_index` (parent)

### `directus_roles`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(100)` (NOT NULL)
- `icon`: `character varying(64)` (NOT NULL, DEFAULT 'supervised_user_circle'::character varying)
- `description`: `text`
- `parent`: `uuid`
- FK `parent` -> `directus_roles(id)` ON DELETE NO ACTION

### `directus_sessions`
- `token`: `character varying(64)` (NOT NULL, PK)
- `user`: `uuid`
- `expires`: `timestamp with time zone` (NOT NULL)
- `ip`: `character varying(255)`
- `user_agent`: `text`
- `share`: `uuid`
- `origin`: `character varying(255)`
- `next_token`: `character varying(64)`
- `oauth_client`: `character varying(255)`
- FK `oauth_client` -> `directus_oauth_clients(client_id)` ON DELETE CASCADE
- FK `share` -> `directus_shares(id)` ON DELETE CASCADE
- FK `user` -> `directus_users(id)` ON DELETE CASCADE
- INDEX `directus_sessions_oauth_client_index` (oauth_client)

### `directus_settings`
- `id`: `integer` (NOT NULL, PK, AUTO, DEFAULT nextval('directus_settings_id_seq'::regclass))
- `project_name`: `character varying(100)` (NOT NULL, DEFAULT 'Directus'::character varying)
- `project_url`: `character varying(255)`
- `project_color`: `character varying(255)` (NOT NULL, DEFAULT '#6644FF'::character varying)
- `project_logo`: `uuid`
- `public_foreground`: `uuid`
- `public_background`: `uuid`
- `public_note`: `text`
- `auth_login_attempts`: `integer` (DEFAULT 25)
- `auth_password_policy`: `character varying(100)`
- `storage_asset_transform`: `character varying(7)` (DEFAULT 'all'::character varying)
- `storage_asset_presets`: `json`
- `custom_css`: `text`
- `storage_default_folder`: `uuid`
- `basemaps`: `json`
- `mapbox_key`: `character varying(255)`
- `module_bar`: `json`
- `project_descriptor`: `character varying(100)`
- `default_language`: `character varying(255)` (NOT NULL, DEFAULT 'en-US'::character varying)
- `custom_aspect_ratios`: `json`
- `public_favicon`: `uuid`
- `default_appearance`: `character varying(255)` (NOT NULL, DEFAULT 'auto'::character varying)
- `default_theme_light`: `character varying(255)`
- `theme_light_overrides`: `json`
- `default_theme_dark`: `character varying(255)`
- `theme_dark_overrides`: `json`
- `report_error_url`: `character varying(255)`
- `report_bug_url`: `character varying(255)`
- `report_feature_url`: `character varying(255)`
- `public_registration`: `boolean` (NOT NULL, DEFAULT false)
- `public_registration_verify_email`: `boolean` (NOT NULL, DEFAULT true)
- `public_registration_role`: `uuid`
- `public_registration_email_filter`: `json`
- `visual_editor_urls`: `json`
- `project_id`: `uuid`
- `mcp_enabled`: `boolean` (NOT NULL, DEFAULT false)
- `mcp_allow_deletes`: `boolean` (NOT NULL, DEFAULT false)
- `mcp_prompts_collection`: `character varying(255)` (DEFAULT NULL::character varying)
- `project_owner`: `character varying(255)`
- `project_usage`: `character varying(255)`
- `org_name`: `character varying(255)`
- `product_updates`: `boolean`
- `project_status`: `character varying(255)`
- `ai_openai_api_key`: `text`
- `ai_anthropic_api_key`: `text`
- `ai_system_prompt`: `text`
- `ai_google_api_key`: `text`
- `ai_openai_compatible_api_key`: `text`
- `ai_openai_compatible_base_url`: `text`
- `ai_openai_compatible_name`: `text`
- `ai_openai_compatible_models`: `json`
- `ai_openai_compatible_headers`: `json`
- `ai_openai_allowed_models`: `json`
- `ai_anthropic_allowed_models`: `json`
- `ai_google_allowed_models`: `json`
- `collaborative_editing_enabled`: `boolean` (NOT NULL, DEFAULT false)
- `ai_translation_default_model`: `text`
- `ai_translation_glossary`: `json`
- `ai_translation_style_guide`: `text`
- `license_key`: `character varying(255)` (DEFAULT NULL::character varying)
- `license_token`: `text`
- `mcp_oauth_enabled`: `boolean` (NOT NULL, DEFAULT true)
- `mcp_oauth_dcr_enabled`: `boolean` (NOT NULL, DEFAULT false)
- `mcp_oauth_cimd_enabled`: `boolean` (NOT NULL, DEFAULT true)
- `default_save_action`: `character varying(255)` (NOT NULL, DEFAULT 'save-and-quit'::character varying)
- `preview_base_url`: `character varying(255)`
- `default_exports_folder`: `uuid`
- `ai_openrouter_api_key`: `text`
- `ai_openrouter_models`: `json`
- FK `default_exports_folder` -> `directus_folders(id)` ON DELETE SET NULL
- FK `project_logo` -> `directus_files(id)` ON DELETE NO ACTION
- FK `public_background` -> `directus_files(id)` ON DELETE NO ACTION
- FK `public_favicon` -> `directus_files(id)` ON DELETE NO ACTION
- FK `public_foreground` -> `directus_files(id)` ON DELETE NO ACTION
- FK `public_registration_role` -> `directus_roles(id)` ON DELETE SET NULL
- FK `storage_default_folder` -> `directus_folders(id)` ON DELETE SET NULL

### `directus_shares`
- `id`: `uuid` (NOT NULL, PK)
- `name`: `character varying(255)`
- `collection`: `character varying(64)` (NOT NULL)
- `item`: `character varying(255)` (NOT NULL)
- `role`: `uuid`
- `password`: `character varying(255)`
- `user_created`: `uuid`
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `date_start`: `timestamp with time zone`
- `date_end`: `timestamp with time zone`
- `times_used`: `integer` (DEFAULT 0)
- `max_uses`: `integer`
- FK `collection` -> `directus_collections(collection)` ON DELETE CASCADE
- FK `role` -> `directus_roles(id)` ON DELETE CASCADE
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL

### `directus_translations`
- `id`: `uuid` (NOT NULL, PK)
- `language`: `character varying(255)` (NOT NULL)
- `key`: `character varying(255)` (NOT NULL)
- `value`: `text` (NOT NULL)

### `directus_users`
- `id`: `uuid` (NOT NULL, PK)
- `first_name`: `character varying(50)`
- `last_name`: `character varying(50)`
- `email`: `character varying(128)`
- `password`: `character varying(255)`
- `location`: `character varying(255)`
- `title`: `character varying(50)`
- `description`: `text`
- `tags`: `json`
- `avatar`: `uuid`
- `language`: `character varying(255)` (DEFAULT NULL::character varying)
- `tfa_secret`: `character varying(255)`
- `status`: `character varying(16)` (NOT NULL, DEFAULT 'active'::character varying)
- `role`: `uuid`
- `token`: `character varying(255)`
- `last_access`: `timestamp with time zone`
- `last_page`: `character varying(255)`
- `provider`: `character varying(128)` (NOT NULL, DEFAULT 'default'::character varying)
- `external_identifier`: `character varying(255)`
- `auth_data`: `json`
- `email_notifications`: `boolean` (DEFAULT true)
- `appearance`: `character varying(255)`
- `theme_dark`: `character varying(255)`
- `theme_light`: `character varying(255)`
- `theme_light_overrides`: `json`
- `theme_dark_overrides`: `json`
- `text_direction`: `character varying(255)` (NOT NULL, DEFAULT 'auto'::character varying)
- FK `role` -> `directus_roles(id)` ON DELETE SET NULL
- UNIQUE (`email`)
- UNIQUE (`external_identifier`)
- UNIQUE (`token`)
- INDEX UNIQUE `directus_users_email_unique` (email)
- INDEX UNIQUE `directus_users_external_identifier_unique` (external_identifier)
- INDEX UNIQUE `directus_users_token_unique` (token)

### `directus_versions`
- `id`: `uuid` (NOT NULL, PK)
- `key`: `character varying(64)` (NOT NULL)
- `name`: `character varying(255)`
- `collection`: `character varying(64)` (NOT NULL)
- `item`: `character varying(255)`
- `hash`: `character varying(255)`
- `date_created`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `date_updated`: `timestamp with time zone` (DEFAULT CURRENT_TIMESTAMP)
- `user_created`: `uuid`
- `user_updated`: `uuid`
- `delta`: `json`
- FK `collection` -> `directus_collections(collection)` ON DELETE CASCADE
- FK `user_created` -> `directus_users(id)` ON DELETE SET NULL
- FK `user_updated` -> `directus_users(id)` ON DELETE NO ACTION

## Schema Lints
- UNIQUE_NULLS_DISTINCT: `directus_flows.directus_flows_operation_unique` (operation) allows duplicate NULLs on (operation)
- UNIQUE_NULLS_DISTINCT: `directus_operations.directus_operations_reject_unique` (reject) allows duplicate NULLs on (reject)
- UNIQUE_NULLS_DISTINCT: `directus_operations.directus_operations_resolve_unique` (resolve) allows duplicate NULLs on (resolve)
- UNIQUE_NULLS_DISTINCT: `directus_users.directus_users_email_unique` (email) allows duplicate NULLs on (email)
- UNIQUE_NULLS_DISTINCT: `directus_users.directus_users_external_identifier_unique` (external_identifier) allows duplicate NULLs on (external_identifier)
- UNIQUE_NULLS_DISTINCT: `directus_users.directus_users_token_unique` (token) allows duplicate NULLs on (token)
- UNINDEXED_FK: `directus_access` (policy) -> `directus_policies` (id)
- UNINDEXED_FK: `directus_access` (role) -> `directus_roles` (id)
- UNINDEXED_FK: `directus_access` (user) -> `directus_users` (id)
- UNINDEXED_FK: `directus_collections` (group) -> `directus_collections` (collection)
- UNINDEXED_FK: `directus_comments` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_comments` (user_updated) -> `directus_users` (id)
- UNINDEXED_FK: `directus_dashboards` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_deployment_projects` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_deployment_runs` (project) -> `directus_deployment_projects` (id)
- UNINDEXED_FK: `directus_deployment_runs` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_deployments` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_files` (folder) -> `directus_folders` (id)
- UNINDEXED_FK: `directus_files` (modified_by) -> `directus_users` (id)
- UNINDEXED_FK: `directus_files` (uploaded_by) -> `directus_users` (id)
- UNINDEXED_FK: `directus_flows` (folder) -> `directus_folders` (id)
- UNINDEXED_FK: `directus_flows` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_folders` (parent) -> `directus_folders` (id)
- UNINDEXED_FK: `directus_notifications` (recipient) -> `directus_users` (id)
- UNINDEXED_FK: `directus_notifications` (sender) -> `directus_users` (id)
- UNINDEXED_FK: `directus_oauth_codes` (client) -> `directus_oauth_clients` (client_id)
- UNINDEXED_FK: `directus_oauth_codes` (user) -> `directus_users` (id)
- UNINDEXED_FK: `directus_oauth_tokens` (user) -> `directus_users` (id)
- UNINDEXED_FK: `directus_operations` (flow) -> `directus_flows` (id)
- UNINDEXED_FK: `directus_operations` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_panels` (dashboard) -> `directus_dashboards` (id)
- UNINDEXED_FK: `directus_panels` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_permissions` (policy) -> `directus_policies` (id)
- UNINDEXED_FK: `directus_presets` (role) -> `directus_roles` (id)
- UNINDEXED_FK: `directus_presets` (user) -> `directus_users` (id)
- UNINDEXED_FK: `directus_revisions` (version) -> `directus_versions` (id)
- UNINDEXED_FK: `directus_roles` (parent) -> `directus_roles` (id)
- UNINDEXED_FK: `directus_sessions` (share) -> `directus_shares` (id)
- UNINDEXED_FK: `directus_sessions` (user) -> `directus_users` (id)
- UNINDEXED_FK: `directus_settings` (default_exports_folder) -> `directus_folders` (id)
- UNINDEXED_FK: `directus_settings` (project_logo) -> `directus_files` (id)
- UNINDEXED_FK: `directus_settings` (public_background) -> `directus_files` (id)
- UNINDEXED_FK: `directus_settings` (public_favicon) -> `directus_files` (id)
- UNINDEXED_FK: `directus_settings` (public_foreground) -> `directus_files` (id)
- UNINDEXED_FK: `directus_settings` (public_registration_role) -> `directus_roles` (id)
- UNINDEXED_FK: `directus_settings` (storage_default_folder) -> `directus_folders` (id)
- UNINDEXED_FK: `directus_shares` (collection) -> `directus_collections` (collection)
- UNINDEXED_FK: `directus_shares` (role) -> `directus_roles` (id)
- UNINDEXED_FK: `directus_shares` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_users` (role) -> `directus_roles` (id)
- UNINDEXED_FK: `directus_versions` (collection) -> `directus_collections` (collection)
- UNINDEXED_FK: `directus_versions` (user_created) -> `directus_users` (id)
- UNINDEXED_FK: `directus_versions` (user_updated) -> `directus_users` (id)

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
