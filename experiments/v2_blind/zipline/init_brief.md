# dbcheck.init.md

schemaHash: `sha256:72f26516c8cbd67127df88d9a5479bc22a6c8cea3fa9f4e94bf3e14666dda0a8`
postgresVersion: `16.16`

## Tables
### `Export`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `completed`: `boolean` (NOT NULL, DEFAULT false)
- `path`: `text` (NOT NULL)
- `files`: `integer` (NOT NULL)
- `size`: `text` (NOT NULL)
- `userId`: `text` (NOT NULL)
- FK `userId` -> `User(id)` ON DELETE CASCADE

### `File`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `deletesAt`: `timestamp(3) with time zone`
- `name`: `text` (NOT NULL)
- `originalName`: `text`
- `size`: `bigint` (NOT NULL)
- `type`: `text` (NOT NULL)
- `views`: `integer` (NOT NULL, DEFAULT 0)
- `maxViews`: `integer`
- `favorite`: `boolean` (NOT NULL, DEFAULT false)
- `password`: `text`
- `anonymous`: `boolean` (NOT NULL, DEFAULT false)
- `userId`: `text`
- `folderId`: `text`
- `discordPreviewMode`: `text`
- `discordComponentEmbed`: `jsonb`
- `uploaderName`: `text`
- `uploaderNote`: `text`
- `fileRequestId`: `text`
- FK `fileRequestId` -> `FileRequest(id)` ON DELETE SET NULL
- FK `folderId` -> `Folder(id)` ON DELETE SET NULL
- FK `userId` -> `User(id)` ON DELETE SET NULL
- INDEX `file_file_request_id_created_at_idx` (fileRequestId, createdAt)
- INDEX `file_folder_id_created_at_idx` (folderId, createdAt)
- INDEX `file_name_idx` (name)
- INDEX `file_user_id_created_at_idx` (userId, createdAt)
- INDEX `file_user_id_size_idx` (userId, size)

### `FileRequest`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `name`: `text` (NOT NULL)
- `vanity`: `text`
- `description`: `text`
- `enabled`: `boolean` (NOT NULL, DEFAULT true)
- `showReceivedFiles`: `boolean` (NOT NULL, DEFAULT false)
- `allowUploaderInfo`: `boolean` (NOT NULL, DEFAULT false)
- `allowUploadOptions`: `boolean` (NOT NULL, DEFAULT true)
- `discordPreviewMode`: `text` (NOT NULL, DEFAULT 'default'::text)
- `discordComponentEmbed`: `jsonb`
- `password`: `text`
- `expiresAt`: `timestamp(3) with time zone`
- `maxFiles`: `integer`
- `maxBytes`: `bigint`
- `closeAtBytes`: `bigint`
- `allowedTypes`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `tagIds`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `folderId`: `text`
- `userId`: `text` (NOT NULL)
- FK `folderId` -> `Folder(id)` ON DELETE SET NULL
- FK `userId` -> `User(id)` ON DELETE CASCADE
- INDEX `file_request_folder_id_idx` (folderId)
- INDEX `file_request_user_id_created_at_idx` (userId, createdAt)
- INDEX UNIQUE `file_request_vanity_key` (vanity)

### `Folder`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `name`: `text` (NOT NULL)
- `public`: `boolean` (NOT NULL, DEFAULT false)
- `parentId`: `text`
- `userId`: `text` (NOT NULL)
- FK `parentId` -> `Folder(id)` ON DELETE SET NULL
- FK `userId` -> `User(id)` ON DELETE CASCADE
- INDEX `folder_parent_id_created_at_idx` (parentId, createdAt)
- INDEX `folder_user_id_created_at_idx` (userId, createdAt)

### `IncompleteFile`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `status`: `"IncompleteFileStatus"` (NOT NULL)
- `chunksTotal`: `integer` (NOT NULL)
- `chunksComplete`: `integer` (NOT NULL)
- `metadata`: `jsonb` (NOT NULL)
- `userId`: `text` (NOT NULL)
- FK `userId` -> `User(id)` ON DELETE CASCADE
- INDEX `incomplete_file_user_id_status_idx` (userId, status)

### `Invite`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `expiresAt`: `timestamp(3) with time zone`
- `code`: `text` (NOT NULL)
- `uses`: `integer` (NOT NULL, DEFAULT 0)
- `maxUses`: `integer`
- `inviterId`: `text` (NOT NULL)
- FK `inviterId` -> `User(id)` ON DELETE CASCADE
- INDEX UNIQUE `invite_code_key` (code)

### `Metric`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `data`: `jsonb` (NOT NULL)
- INDEX `metric_created_at_idx` (createdAt)

### `OAuthProvider`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `userId`: `text` (NOT NULL)
- `provider`: `"OAuthProviderType"` (NOT NULL)
- `username`: `text` (NOT NULL)
- `accessToken`: `text` (NOT NULL)
- `refreshToken`: `text`
- `oauthId`: `text`
- FK `userId` -> `User(id)` ON DELETE RESTRICT
- INDEX UNIQUE `oauth_provider_provider_oauth_id_key` (provider, oauthId)
- INDEX `oauth_provider_user_id_provider_idx` (userId, provider)

### `Tag`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `name`: `text` (NOT NULL)
- `color`: `text` (NOT NULL)
- `userId`: `text`
- FK `userId` -> `User(id)` ON DELETE SET NULL
- INDEX UNIQUE `tag_name_key` (name)

### `Thumbnail`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `path`: `text` (NOT NULL)
- `fileId`: `text` (NOT NULL)
- FK `fileId` -> `File(id)` ON DELETE CASCADE
- INDEX UNIQUE `thumbnail_file_id_key` (fileId)
- INDEX `thumbnail_path_idx` (path)

### `Url`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `code`: `text` (NOT NULL)
- `vanity`: `text`
- `destination`: `text` (NOT NULL)
- `views`: `integer` (NOT NULL, DEFAULT 0)
- `maxViews`: `integer`
- `password`: `text`
- `enabled`: `boolean` (NOT NULL, DEFAULT true)
- `userId`: `text`
- `discordPreviewMode`: `text` (NOT NULL, DEFAULT 'destination'::text)
- `discordComponentEmbed`: `jsonb`
- FK `userId` -> `User(id)` ON DELETE SET NULL
- INDEX UNIQUE `url_code_vanity_key` (code, vanity)
- INDEX `url_user_id_idx` (userId)

### `User`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `username`: `text` (NOT NULL)
- `password`: `text`
- `avatar`: `text`
- `token`: `text` (NOT NULL)
- `role`: `"Role"` (NOT NULL, DEFAULT 'USER'::"Role")
- `view`: `jsonb` (NOT NULL, DEFAULT '{}'::jsonb)
- `totpSecret`: `text`
- `quickLinks`: `jsonb` (NOT NULL, DEFAULT '[]'::jsonb)
- INDEX UNIQUE `user_token_key` (token)
- INDEX UNIQUE `user_username_key` (username)

### `UserPasskey`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `lastUsed`: `timestamp(3) with time zone`
- `name`: `text` (NOT NULL)
- `reg`: `jsonb` (NOT NULL)
- `userId`: `text` (NOT NULL)
- FK `userId` -> `User(id)` ON DELETE CASCADE
- INDEX `user_passkey_user_id_last_used_idx` (userId, lastUsed)

### `UserQuota`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `filesQuota`: `"UserFilesQuota"` (NOT NULL)
- `maxBytes`: `text`
- `maxFiles`: `integer`
- `maxUrls`: `integer`
- `userId`: `text`
- FK `userId` -> `User(id)` ON DELETE CASCADE
- INDEX UNIQUE `user_quota_user_id_key` (userId)

### `UserSession`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `ua`: `text` (NOT NULL)
- `client`: `text` (NOT NULL)
- `device`: `text` (NOT NULL)
- `userId`: `text` (NOT NULL)
- `oauthProvider`: `"OAuthProviderType"`
- `oidcIdToken`: `text`
- FK `userId` -> `User(id)` ON DELETE CASCADE
- INDEX `user_session_user_id_created_at_idx` (userId, createdAt)

### `Zipline`
- `id`: `text` (NOT NULL, PK)
- `createdAt`: `timestamp(3) with time zone` (NOT NULL, DEFAULT now())
- `updatedAt`: `timestamp(3) with time zone` (NOT NULL)
- `firstSetup`: `boolean` (NOT NULL, DEFAULT true)
- `coreReturnHttpsUrls`: `boolean` (NOT NULL, DEFAULT false)
- `coreDefaultDomain`: `text`
- `coreTempDirectory`: `text` (NOT NULL)
- `coreTrustProxy`: `boolean` (NOT NULL, DEFAULT false)
- `chunksEnabled`: `boolean` (NOT NULL, DEFAULT true)
- `chunksMax`: `text` (NOT NULL, DEFAULT '95mb'::text)
- `chunksSize`: `text` (NOT NULL, DEFAULT '25mb'::text)
- `tasksDeleteInterval`: `text` (NOT NULL, DEFAULT '30m'::text)
- `tasksClearInvitesInterval`: `text` (NOT NULL, DEFAULT '30m'::text)
- `tasksMaxViewsInterval`: `text` (NOT NULL, DEFAULT '30m'::text)
- `tasksThumbnailsInterval`: `text` (NOT NULL, DEFAULT '30m'::text)
- `tasksMetricsInterval`: `text` (NOT NULL, DEFAULT '30m'::text)
- `tasksCleanThumbnailsInterval`: `text` (NOT NULL, DEFAULT '1d'::text)
- `filesRoute`: `text` (NOT NULL, DEFAULT '/u'::text)
- `filesLength`: `integer` (NOT NULL, DEFAULT 6)
- `filesDefaultFormat`: `text` (NOT NULL, DEFAULT 'random'::text)
- `filesDisabledTypes`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `filesDisabledTypesDefault`: `text`
- `filesDisabledExtensions`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `filesMaxFileSize`: `text` (NOT NULL, DEFAULT '100mb'::text)
- `filesDefaultExpiration`: `text`
- `filesMaxExpiration`: `text`
- `filesAssumeMimetypes`: `boolean` (NOT NULL, DEFAULT false)
- `filesDefaultDateFormat`: `text` (NOT NULL, DEFAULT 'YYYY-MM-DD_HH:mm:ss'::text)
- `filesRemoveGpsMetadata`: `boolean` (NOT NULL, DEFAULT false)
- `filesRandomWordsNumAdjectives`: `integer` (NOT NULL, DEFAULT 2)
- `filesRandomWordsSeparator`: `text` (NOT NULL, DEFAULT '-'::text)
- `filesDefaultCompressionFormat`: `text` (DEFAULT 'jpg'::text)
- `filesMaxFilesPerUpload`: `integer` (NOT NULL, DEFAULT 1000)
- `filesExtensionlessUrls`: `boolean` (NOT NULL, DEFAULT false)
- `urlsRoute`: `text` (NOT NULL, DEFAULT '/go'::text)
- `urlsLength`: `integer` (NOT NULL, DEFAULT 6)
- `featuresImageCompression`: `boolean` (NOT NULL, DEFAULT true)
- `featuresRobotsTxt`: `boolean` (NOT NULL, DEFAULT true)
- `featuresHealthcheck`: `boolean` (NOT NULL, DEFAULT true)
- `featuresUserRegistration`: `boolean` (NOT NULL, DEFAULT false)
- `featuresOauthRegistration`: `boolean` (NOT NULL, DEFAULT false)
- `featuresDeleteOnMaxViews`: `boolean` (NOT NULL, DEFAULT true)
- `featuresThumbnailsEnabled`: `boolean` (NOT NULL, DEFAULT true)
- `featuresThumbnailsNumberThreads`: `integer` (NOT NULL, DEFAULT 4)
- `featuresThumbnailsFormat`: `text` (NOT NULL, DEFAULT 'jpg'::text)
- `featuresThumbnailsInstantaneous`: `boolean` (NOT NULL, DEFAULT false)
- `featuresMetricsEnabled`: `boolean` (NOT NULL, DEFAULT true)
- `featuresMetricsAdminOnly`: `boolean` (NOT NULL, DEFAULT false)
- `featuresMetricsShowUserSpecific`: `boolean` (NOT NULL, DEFAULT true)
- `featuresVersionChecking`: `boolean` (NOT NULL, DEFAULT true)
- `invitesEnabled`: `boolean` (NOT NULL, DEFAULT true)
- `invitesLength`: `integer` (NOT NULL, DEFAULT 6)
- `websiteTitle`: `text` (NOT NULL, DEFAULT 'Zipline'::text)
- `websiteTitleLogo`: `text`
- `websiteExternalLinks`: `jsonb` (NOT NULL, DEFAULT '[{"url": "https://github.com/diced/zipline", "name": "GitHub"}, {"url": "https://zipline.diced.sh/", "name": "Documentation"}]'::jsonb)
- `websiteLoginBackground`: `text`
- `websiteLoginBackgroundBlur`: `boolean` (NOT NULL, DEFAULT true)
- `websiteDefaultAvatar`: `text`
- `websiteTos`: `text`
- `websiteThemeDefault`: `text` (NOT NULL, DEFAULT 'system'::text)
- `websiteThemeDark`: `text` (NOT NULL, DEFAULT 'builtin:dark_gray'::text)
- `websiteThemeLight`: `text` (NOT NULL, DEFAULT 'builtin:light_gray'::text)
- `oauthBypassLocalLogin`: `boolean` (NOT NULL, DEFAULT false)
- `oauthLoginOnly`: `boolean` (NOT NULL, DEFAULT false)
- `oauthDiscordClientId`: `text`
- `oauthDiscordClientSecret`: `text`
- `oauthDiscordRedirectUri`: `text`
- `oauthDiscordAllowedIds`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `oauthDiscordDeniedIds`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `oauthGoogleClientId`: `text`
- `oauthGoogleClientSecret`: `text`
- `oauthGoogleRedirectUri`: `text`
- `oauthGithubClientId`: `text`
- `oauthGithubClientSecret`: `text`
- `oauthGithubRedirectUri`: `text`
- `oauthOidcClientId`: `text`
- `oauthOidcClientSecret`: `text`
- `oauthOidcAuthorizeUrl`: `text`
- `oauthOidcTokenUrl`: `text`
- `oauthOidcUserinfoUrl`: `text`
- `oauthOidcRedirectUri`: `text`
- `mfaTotpEnabled`: `boolean` (NOT NULL, DEFAULT false)
- `mfaTotpIssuer`: `text` (NOT NULL, DEFAULT 'Zipline'::text)
- `mfaPasskeysEnabled`: `boolean` (NOT NULL, DEFAULT false)
- `mfaPasskeysRpID`: `text`
- `mfaPasskeysOrigin`: `text`
- `ratelimitEnabled`: `boolean` (NOT NULL, DEFAULT true)
- `ratelimitMax`: `integer` (NOT NULL, DEFAULT 10)
- `ratelimitWindow`: `integer`
- `ratelimitAdminBypass`: `boolean` (NOT NULL, DEFAULT true)
- `ratelimitAllowList`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `httpWebhookOnUpload`: `text`
- `httpWebhookOnShorten`: `text`
- `discordWebhookUrl`: `text`
- `discordUsername`: `text`
- `discordAvatarUrl`: `text`
- `discordOnUploadWebhookUrl`: `text`
- `discordOnUploadUsername`: `text`
- `discordOnUploadAvatarUrl`: `text`
- `discordOnUploadContent`: `text`
- `discordOnUploadEmbed`: `jsonb`
- `discordOnShortenWebhookUrl`: `text`
- `discordOnShortenUsername`: `text`
- `discordOnShortenAvatarUrl`: `text`
- `discordOnShortenContent`: `text`
- `discordOnShortenEmbed`: `jsonb`
- `pwaEnabled`: `boolean` (NOT NULL, DEFAULT false)
- `pwaTitle`: `text` (NOT NULL, DEFAULT 'Zipline'::text)
- `pwaShortName`: `text` (NOT NULL, DEFAULT 'Zipline'::text)
- `pwaDescription`: `text` (NOT NULL, DEFAULT 'Zipline'::text)
- `pwaThemeColor`: `text` (NOT NULL, DEFAULT '#000000'::text)
- `pwaBackgroundColor`: `text` (NOT NULL, DEFAULT '#000000'::text)
- `domains`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `coreTrustedProxies`: `text[]` (NOT NULL, DEFAULT '{}'::text[])
- `oauthOidcEndSessionUrl`: `text`
- `fileRequestsRoute`: `text` (NOT NULL, DEFAULT '/request'::text)
- `httpWebhookOnFileRequest`: `text`
- `discordOnFileRequestWebhookUrl`: `text`
- `discordOnFileRequestUsername`: `text`
- `discordOnFileRequestAvatarUrl`: `text`
- `discordOnFileRequestContent`: `text`
- `discordOnFileRequestEmbed`: `jsonb`
- `featuresFileRequests`: `boolean` (NOT NULL, DEFAULT true)

### `_FileToTag`
- `A`: `text` (NOT NULL, PK)
- `B`: `text` (NOT NULL, PK)
- FK `A` -> `File(id)` ON DELETE CASCADE
- FK `B` -> `Tag(id)` ON DELETE CASCADE
- INDEX `file_to_tag_tag_id_idx` (B)

## Schema Lints
- UNIQUE_NULLS_DISTINCT: `FileRequest.file_request_vanity_key` (vanity) allows duplicate NULLs on (vanity)
- UNIQUE_NULLS_DISTINCT: `OAuthProvider.oauth_provider_provider_oauth_id_key` (provider, oauthId) allows duplicate NULLs on (oauthId)
- UNIQUE_NULLS_DISTINCT: `Url.url_code_vanity_key` (code, vanity) allows duplicate NULLs on (vanity)
- UNIQUE_NULLS_DISTINCT: `UserQuota.user_quota_user_id_key` (userId) allows duplicate NULLs on (userId)
- UNINDEXED_FK: `Export` (userId) -> `User` (id)
- UNINDEXED_FK: `Invite` (inviterId) -> `User` (id)
- UNINDEXED_FK: `Tag` (userId) -> `User` (id)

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
