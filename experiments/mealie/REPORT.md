# Mealie v3.33.0 benchmark setup (pre-scored)

Mealie is ready for the parent's scored `dbcheck run`. Only `dbcheck init`, seeding, and an independent HTTP + PostgreSQL log audit ran here; `dbcheck run` was intentionally left for the parent.

## Setup

- Target: [mealie-recipes/mealie `v3.33.0`](https://github.com/mealie-recipes/mealie/tree/43922816a2b8a06c232a7c290e3f9bf58caa831b) (`43922816a2b8a06c232a7c290e3f9bf58caa831b`), unmodified checkout at `../dbcheck-mealie`.
- Runtime on Windows: Python 3.14.7 via `uv sync --frozen --no-dev --extra pgsql --no-install-package python-ldap`.
  - `python-ldap==3.4.8` fails to compile on Windows without OpenLDAP C headers, and `mealie/core/security/security.py` imports `LDAPProvider` eagerly even when `LDAP_ENABLED=false`. [target.py](target.py) installs a fail-closed `sys.modules["ldap"]` guard that raises if accessed. No Mealie source file is modified.
  - `PRODUCTION=true`, `TESTING=true` (skips mounting the SPA frontend and logs to stdout; no-op on Postgres), `LDAP_ENABLED=false`, `OIDC_AUTH_ENABLED=false`, `ALLOW_SIGNUP=false`, empty `SMTP_HOST` and `OPENAI_API_KEY`.
- Database: isolated `dbcheck-mealie-pg16` (`postgres:16-alpine`, PostgreSQL `16.16`, `work_mem=8MB`) bound to `127.0.0.1:55436`.
- Local auth: [prepare.py](prepare.py) creates a random local secret at `../dbcheck-mealie/.dbcheck/data/.secret` and signs an HS256 `LongLiveToken` JWT written only to `../dbcheck-mealie/dbcheck.flows.json` (gitignored/external). [target.py](target.py) seeds that exact token for the synthetic admin user (`bench@example.invalid`).
- Note on IDs: Mealie validates IDs as Pydantic `UUID4`, so `det_uuid` sets RFC 4122 version-4 bits on deterministic SHA-256 digests.
- Note on `appAbout.version`: Mealie's source `__version__` is `"develop"` in the tagged checkout; commit SHA `43922816a2b8a06c232a7c290e3f9bf58caa831b` identifies the release.

## `dbcheck init` and fixture

- `dbcheck init --repo ../dbcheck-mealie` succeeded: `schemaHash=sha256:78ffd5152a3042ef4e42cd980ca41285cf11e92fa1df194e248c8dc1b355251c`, `70` tables, `141` discovered routes.
  - Static route discovery dropped enclosing `APIRouter` prefixes (e.g., `GET /suggestions` instead of `GET /api/recipes/suggestions`), so [prepare.py](prepare.py) supplies the verified `/api/...` paths.
- `dbcheck_tpl_scale` holds `62,390` public rows (`target.py seed` via `seed.customSeedCommand`):
  - `2,000` recipes (newest `200` share identical `created_at` to exercise tie-breaking), `2,000` `recipe_settings`, `2,000` `recipe_nutrition`, `6,000` `recipe_instructions`.
  - `120` tags (`16,000` links, `8` tags/recipe), `20` categories (`4,000` links, `2`/recipe), `30` tools (`6,000` links, `3`/recipe).
  - `200` foods (`food-0` = `garlic`, UUID `b0346dc4-175a-42c3-9f0c-db124380b060`), `12` units, `24,000` ingredients (`12`/recipe).
  - `1` synthetic user, `1` `long_live_tokens` row, plus default group/household and preferences created via Mealie's own init helpers.
- `dbcheck.flows.json` configures 8 `dual_limit` probes (`smallLimit=5`, `largeLimit=50`) using `limitParam="perPage"` for list routes and `limitParam="limit"` for `/api/recipes/suggestions`.
  - Mealie uses 1-based `page=` instead of `offset=`, so `dbcheck`'s `pagination` mode is intentionally omitted from `dbcheck.flows.json`.

## Independent API and SQL measurements

Measured by [audit.py](audit.py) on a temporary clone `dbcheck_tmp_mealie_audit` (dropped after completion) using PostgreSQL `log_statement='all'` + `auto_explain.log_min_duration='0ms'` between `RAISE LOG` markers, with the same `Authorization: Bearer <token>` identity and one warm-up request per endpoint. Full sanitized output: [observations.json](observations.json).

| Endpoint | Param | `5` returned / SQL | `50` returned / SQL | Notes |
|---|---:|---:|---:|---|
| `/api/recipes` | `perPage` | 5 / 13 SELECT | 50 / 13 SELECT | Flat. 8 tags/recipe. Seq scan on `recipes` (2,000 rows), `recipes_to_tools` (6,000), `recipes_to_categories` (4,000). |
| `/api/recipes?orderBy=name&orderDirection=asc` | `perPage` | 5 / 13 SELECT | 50 / 13 SELECT | Flat. Adds seq scan on `recipes` for sort. |
| `/api/recipes?search=garlic` | `perPage` | 5 / 14 SELECT (+2 SET) | 50 / 14 SELECT (+2 SET) | Flat query count; `total=200`. Seq scans on `recipes` (6 scans across count/page subqueries) plus `recipes_to_categories` and `recipes_to_tools` at 50; `recipes_ingredients` used index scan in the saved run (seq-scanned in an earlier run). |
| `/api/recipes?tags=tag-0` | `perPage` | 5 / 14 SELECT | 50 / 14 SELECT | Flat; `total=200`. |
| `/api/recipes?foods=<garlic_uuid>` | `perPage` | 5 / 13 SELECT | 50 / 13 SELECT | Flat; `total=200`. |
| `/api/organizers/tags` | `perPage` | 5 / 9 SELECT | 50 / 9 SELECT | Flat; `total=120`. |
| `/api/foods` | `perPage` | 5 / 12 SELECT | 50 / 12 SELECT | Flat; `total=200`. |
| `/api/recipes/suggestions?foods=<garlic_uuid>&maxMissingFoods=12` | `limit` | **5 / 176 SELECT** | **50 / 615 SELECT** | **Real N+1 (+9.76 q/item)**. `50` fires `200x households`, `199x ingredient_food_extras`, `199x ingredient_foods_aliases` (3 lazy SELECTs per distinct missing food), plus seq scans on `recipes_ingredients` (24,000 rows), `recipes` (2,000), `recipe_settings` (2,000), `recipes_to_categories`, and `recipes_to_tools`. |
| `/api/recipes/recipe-0` (detail smoke) | n/a | 1 / 24 SELECT | n/a | 12 ingredients, 8 tags, 2 categories, 3 tools. |

- No temporary disk spills logged on any probe at `work_mem=8MB`.
- Without `maxMissingFoods=12`, `/api/recipes/suggestions` returned `0` items at both limits (default `max_missing_foods=5`, while seeded recipes have `12` ingredients and `1` match). `prepare.py` and `dbcheck.flows.json` already include `maxMissingFoods=12`.
- Page-number pagination (`perPage=10` and `50`, first 200 items plus past-end page) matched `SELECT id FROM recipes ORDER BY ... , id ASC` exactly with `200/200` distinct IDs and accurate totals on both default `created_at DESC` (with 200 tied timestamps) and `name ASC`.
- Root cause of `/api/recipes/suggestions` N+1: `_suggestion_loader_options()` in `../dbcheck-mealie/mealie/repos/_recipe_suggestions.py` eager-loads `food.substitutions.substitute_food` but omits `food.extras`, `food.aliases`, and `food.households_with_ingredient_food`, which `IngredientFoodOut.model_validate` accesses per missing food.

## Run instructions (Windows)

The sibling checkout `../dbcheck-mealie` is already configured and `dbcheck_tpl_scale` is seeded on `dbcheck-mealie-pg16` (`127.0.0.1:55436`). From the `dbcheck` root:

~~~powershell
python -m dbcheck.cli run --repo ../dbcheck-mealie --json
~~~

To re-run the independent audit (uses the existing `dbcheck_tpl_scale`, or pass `--rebuild-template` to reseed):

~~~powershell
python experiments/mealie/audit.py
~~~

Fresh setup from scratch:

~~~powershell
git clone --depth 1 --branch v3.33.0 https://github.com/mealie-recipes/mealie.git ../dbcheck-mealie
uv --directory ../dbcheck-mealie sync --frozen --no-dev --extra pgsql --no-install-package python-ldap --python C:\Python314\python.exe
python experiments/mealie/prepare.py
python experiments/mealie/audit.py --rebuild-template
~~~

## Blockers and caveats

- `python-ldap==3.4.8` cannot compile on Windows without OpenLDAP headers; mitigated with a fail-closed import guard in [target.py](target.py) rather than editing Mealie or installing unofficial binary wheels.
- `recipes` has only `2,000` rows at default scale (`scaleRowsPerRootTable=2000`), below `dbcheck`'s default `seq_scan_min_rows=5000`; `recipes_ingredients` (`24,000`), `recipes_to_tags` (`16,000`), and `recipes_to_tools` (`6,000`) exceed `5,000`.
- `dbcheck`'s `pagination` mode assumes 0-based `offset=`, so Mealie's 1-based `page=` pagination is verified in [audit.py](audit.py) instead of `dbcheck.flows.json`.
- Notice `docker logs --since` was used in [audit.py](audit.py) because `--tail 12000` dropped the start marker on `/api/recipes/suggestions?limit=5` due to `auto_explain` volume.
