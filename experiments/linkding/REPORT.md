# Linkding field test | 25 December 2026

**A client paging through a static bookmark collection received duplicates and missed records.** With 10 results per page, the first 198 positions contained 87 distinct bookmarks. The database still contained all 198. The performance suite raised no alert on that endpoint.

This is an independent local reproduction on [Linkding v1.47.0](https://github.com/sissbruecker/linkding/tree/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f), a self-hosted Django bookmark manager. The [GitHub repository](https://github.com/sissbruecker/linkding) had 11,561 stars when checked. Stars measure interest. I have no verified deployment or active-user count. No production data or hosted instance was involved.

## What ran

- The target was the published release at commit 24b5ad6, with its original migrations, API, serializers, ORM and PostgreSQL 16.16. The adapter translated database environment variables and ran Django's local server. No tracked Linkding files changed.
- The fixture created 2,000 accounts, 60,000 bookmarks and 40,000 bookmark-tag links. One account owned 20,000 bookmarks. I used one authenticated client, so the results describe data volume and query behavior, not concurrent capacity.
- I ran dbcheck at ced0131. The [experiment](run.py) and [Django adapter](target.py) are separate from the detector. [Observations](observations.json) include finding IDs, PostgreSQL plan excerpts, indexes and ordered result IDs. The synthetic API token is excluded.
- The test used a dedicated container on 127.0.0.1 port 55433. I dropped its managed databases and stopped that container after the run. The demo container stayed up.

## Where the default workflow failed

With the migration command configured, init found 21 tables and zero routes. It missed Django REST Framework's [router registrations](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/bookmarks/api/routes.py). The generated brief then instructed the reader to avoid endpoints absent from the empty list.

I supplied four real GET routes. The stock run stopped on the first COPY row for django_content_type because Django had already created ID 1. It sent no HTTP probes. [Scale generation](../../dbcheck/seed/scale_gen.py) assigns integer identifiers starting at one. Changing the starting ID alone would leave authentication, user profiles and other relationships unresolved.

To evaluate detection separately, I used the Django ORM to populate a fresh, migrated database and called [run_s2_scale_explain](../../dbcheck/suites/s2_scale_explain.py) unchanged. The four alerts below came from that run. The normal CLI did not finish. S1, S3 and S4 were outside this read-only workload.

## Checking the detector independently

I captured SQL through Django's CaptureQueriesContext on separate requests. I reran the captured bookmark SELECTs with PostgreSQL EXPLAIN ANALYZE and inspected pg_indexes. These checks used neither dbcheck's SQL counters nor its plan parser.

| GET route | Django queries at 5 / 50 results | dbcheck alerts | Independent verdict |
|---|---:|---:|---|
| /api/bookmarks/ | 6 / 6 | 0 | Query count stayed flat. Pagination failed the separate ID check. |
| /api/bookmarks/archived/ | 6 / 6 | 2 | Both queries used the owner index. PostgreSQL filtered 19,801 of 20,000 candidates. The sequential-scan label was wrong. |
| /api/bookmarks/shared/ | 6 / 6 | 2 | Both queries sequentially scanned 60,000 bookmarks and filtered 58,378. The scan was real. An index benefit remains untested. |
| /api/tags/ | 4 / 4 | 0 | Both page sizes returned the requested number with constant query count. |

Each flagged route issued a count and a page query. Four alerts describe two access patterns. The [plan classifier](../../dbcheck/suites/s2_scale_explain.py) assigns seq_scan_missing_index to every flagged node except disk spills. The [extractor](../../dbcheck/analyze/explain_extract.py) also flags high filtering on indexed scans. This explains the mismatch. No candidate index was created or benchmarked. The data does not establish four missing indexes.

The flat counts agree with the [list serializer](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/bookmarks/api/serializers.py#L24-L29), which fetches tags for the page together. I found no N+1 behavior on these paths.

## The missed correctness bug

The [API](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/docs/src/content/docs/api.md#L36-L37) supports limit and offset. I modeled a batch import by assigning the newest 200 personal bookmarks the same timestamp. Two were archived, leaving 198 eligible. I queried PostgreSQL directly for their IDs, then read consecutive HTTP pages without any writes. I counted exactly 198 positions, trimming the last page to exclude older records.

| Page size | Distinct eligible IDs returned | Eligible IDs absent from first 198 positions |
|---:|---:|---:|
| 10 | 87 | 111 |
| 20 | 88 | 110 |
| 50 | 92 | 106 |

Two sweeps returned identical ID sequences at each size. At size 10, pages one and two shared seven IDs. For example, bookmark 19809 appeared in both. No records were deleted. This can affect exports or synchronization clients that rely on consecutive pages.

The [default sort](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/bookmarks/queries.py#L299-L309) orders only by date_added descending. The captured SQL confirmed no unique secondary key. Tied rows can change places as LIMIT and OFFSET change. The exact overlap depends on the data and plan. S2 varies the limit to count queries, but never compares result IDs across offsets. This check is outside its current contract.

## Decision for the next iteration

I recommend making the default workflow accept an application-owned seed command first. That would let this fixture run through the normal CLI and archive path. Then separate observed plan types from proposed fixes and evaluate an optional pagination check with an explicit ID field and a stable dataset. That check should include both tied and unique timestamps. No changes to dbcheck or Linkding were made in response to these findings.

## Reproduction on this Windows machine

Use the existing editable dbcheck installation in conda base. The sibling checkout uses a separate Python 3.13 environment because its dependencies differ. From the dbcheck root, the initial setup was:

~~~powershell
git clone --depth 1 --branch v1.47.0 https://github.com/sissbruecker/linkding.git ../dbcheck-linkding
Push-Location ../dbcheck-linkding
New-Item -ItemType Directory -Force data
uv sync --frozen --no-dev --no-install-package uwsgi --python C:/Users/manth/anaconda3/python.exe
uv pip install "psycopg[binary]==3.3.11"
Pop-Location
~~~

For an existing prepared checkout, run only the following commands with Docker available.

~~~powershell
python experiments/linkding/run.py --stock
python experiments/linkding/run.py
~~~

The first command prints the nested CLI's result, including the expected seeding failure. Its wrapper can exit successfully even when the nested CLI fails. The second writes local s2.json, django.json and pages.json under experiments/linkding/.dbcheck. The stock command leaves its generated brief and can leave templates after failure. The second command drops its own temporary database. The committed observation file records this run separately.
