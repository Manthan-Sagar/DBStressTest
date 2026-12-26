# Paperless-ngx fixture prep and independent audit

Paperless-ngx v3.6.3 (`53e5bf00b0c128b4b97abf112851c0448d22293c`) migrated all 77 tables on PostgreSQL 16.16 (`dbcheck-paperless-pg16`, `127.0.0.1:55441`) and served its real Django REST API on Windows. Independent SQL vs HTTP checks matched on seven tag/document filters and caught duplicate rows and an inflated total on `tags__name__icontains`.

## Setup

- Upstream clone: `../dbcheck-paperless`, pinned at tag `v3.6.3` (commit `53e5bf00b0c128b4b97abf112851c0448d22293c`, tag object `96271642e30ab858bf812bdb70228e478c893bf8`). No tracked upstream files were modified.
- Windows venv (`../dbcheck-paperless/.venv`, Python 3.13.9): installed core Django/DRF/PostgreSQL runtime dependencies plus `python-magic-bin==0.4.14` (bundled `libmagic`) and `psycopg[binary]==3.3.8`. Excluded Linux/heavy packages not imported on the API filter path: `torch`, `sentence-transformers`, `llama-index-*`, `ocrmypdf`, `sqlite-vec`, and `psycopg-c`.
- Disabled integrations in [target.py](target.py): `LocMemCache`, `InMemoryChannelLayer`, `PAPERLESS_DB_READ_CACHE_ENABLED=no`, `PAPERLESS_AI_ENABLED=NO`, `PAPERLESS_TIKA_ENABLED=NO`, `PAPERLESS_ENABLE_UPDATE_CHECK=NO`, `PAPERLESS_OCR_MODE=off`, default localhost SMTP (disabled), and no Celery worker/beat. Audit log stayed enabled to keep upstream default schema migrations.
- Synthetic secret key lives only in `../dbcheck-paperless/.dbcheck/secret_key`; DRF token lives only in `../dbcheck-paperless/dbcheck.flows.json`.
- `dbcheck init` output: `schemaHash=sha256:f709befdfef063b19abf84f95d32d948eca7f0e1eefdb53f3dd6ce3ee806d49e`, `tables=77`, `routes=0`.
- Fixture (`scaleRowsPerRootTable=2000`): 200 synthetic users plus guardian's `AnonymousUser` (201 rows), 6,000 documents (4,000 owned by non-superuser `reader0`, 50 non-owned explicitly shared via `UserObjectPermission`, 1,950 private to other users), 12 tags owned by `reader0` (`alpha`, `beta`, `gamma`, `delta`, two inbox tags `inbox-a`/`inbox-b`, three `grp-*` tags, `other-a`, `other-b`, `unused`), and 9,106 document-tag links. The newest 200 `reader0` documents share one `created` date.

## Independent HTTP vs SQL results

[audit.py](audit.py) created `dbcheck_tmp_paperless_audit`, ran upstream migrations and seeding, started `runserver`, checked HTTP responses against direct PostgreSQL queries, logged server SQL counts at `page_size=5` and `page_size=50`, and dropped the temporary clone. Evidence is saved in [observations.json](observations.json).

- Health (`GET /accounts/login/`): `200`. Unauthenticated `GET /api/documents/`: `401`. Past-end `GET /api/documents/?page=9999&page_size=25`: `404`.
- All 9 cases emitted 16 PostgreSQL statements at both `page_size=5` and `page_size=50` (flat query count).

| Case | Path | SQL total | API count | Returned / distinct (4 pages) | Exact order |
|---|---|---:|---:|---:|---|
| `all` | `/api/documents/` | 4050 | 4050 | 100 / 100 | true |
| `tags_all_2` | `/api/documents/?tags__id__all=1,2` | 667 | 667 | 100 / 100 | true |
| `tags_all_3` | `/api/documents/?tags__id__all=1,2,3` | 134 | 134 | 100 / 100 | true |
| `tags_in` | `/api/documents/?tags__id__in=1,2,3` | 2944 | 2944 | 100 / 100 | true |
| `tags_none` | `/api/documents/?tags__id__none=1,2` | 1373 | 1373 | 100 / 100 | true |
| `inbox_true` | `/api/documents/?is_in_inbox=true` | 200 | 200 | 100 / 100 | true |
| `tag_name_grp` | `/api/documents/?tags__name__icontains=grp-` | 1600 | **3600** | 100 / **45** (55 dupes) | **false** |
| `is_tagged_true` | `/api/documents/?is_tagged=true` | 3554 | 3554 | 100 / 100 | true |
| `is_tagged_false` | `/api/documents/?is_tagged=false` | 496 | 496 | 100 / 100 | true |

### Confirmed upstream defect: `tags__name__icontains`

`DocumentViewSet.get_queryset()` (`../dbcheck-paperless/src/documents/views.py:1185-1193`) omits `.distinct()` on the assumption that M2M filters deduplicate themselves. `ObjectFilter` (`tags__id__in`) and `InboxFilter` (`is_in_inbox=true`) call `.distinct()`, so both matched SQL. `DocumentFilterSet.Meta.fields` (`../dbcheck-paperless/src/documents/filters.py:977`) exposes `tags__name` (`istartswith`, `iendswith`, `icontains`, `iexact`) via default django-filter `CharFilter` without `.distinct()`.

In the fixture, 1,200 documents carry two `grp-*` tags (`grp-0`, `grp-1`) and 400 carry three (`grp-0`, `grp-1`, `grp-2`). `1200 * 2 + 400 * 3 = 3600`, matching the inflated API count. Sample repeated IDs in the first 100 positions: `[3891, 3892, 3893, 3894, 3901]`.

## Gaps and dbcheck config notes

1. **Page-number vs offset pagination.** `StandardPagination` (`../dbcheck-paperless/src/paperless/views.py:66-70`) uses 1-indexed `page` and `page_size`. `dbcheck/suites/pagination.py:125` sends `offset = page_idx * page_size`, so `dbcheck.flows.json` uses `dual_limit` (`limitParam: "page_size"`) on 8 ordinary routes and omits `mode: "pagination"`.
2. **Route discovery.** `dbcheck init` reported `routes=0`, missing DRF router registrations in `src/paperless/urls.py`.
3. **Excluded paths.** Tantivy search (`?text=...`), OCR/consumption pipelines, LLM indexing, and frontend build (`src-ui`) were skipped; the audit covers PostgreSQL-backed metadata filtering only.

## Commands

Prepared local files in `../dbcheck-paperless`: `dbcheck.config.json`, `dbcheck.init.md`, `dbcheck.flows.json`.

~~~powershell
python experiments/paperless/prepare.py
python experiments/paperless/audit.py
python -m dbcheck.cli run --repo ../dbcheck-paperless --json
~~~

`dbcheck run` has not been executed yet; parent can run it against the prepared config and flows.
