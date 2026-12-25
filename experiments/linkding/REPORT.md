# Linkding field test | 25 December 2026

## CLI regression after the first field test

**The standard CLI now reproduces the pagination fault on unmodified Linkding v1.47.0.** On the same 2,000-account fixture, init discovered 21 tables and 28 DRF routes. The test touched four routes. The scale template held 104,222 public rows including Django metadata. No model runs during the CLI tests.

The original test below used an independent sweep of 198 positions. The current CLI samples three pages of ten by default. Of 30 positions, only 17 IDs were distinct. Eight IDs appeared on multiple pages, some more than twice. Two sweeps returned the same sequences. I checked the first 30 IDs in [the independent capture](observations.json). Both counts and all five sample duplicate IDs agreed with the CLI. The saved finding is `pagination_overlap_fab72664`.

[The control test](../../tests/test_linkding_cli.py) runs the CLI, checks the archived findings, then verifies the ID twice. Verification failed on the release and passed after the test added `-pk` to the descending date sort in a temporary copy. The secondary key makes ordering deterministic when timestamps tie. The control checks this finding only. It does not assess concurrent writes or prove complete pagination across the entire collection.

The archive still reports four query observations. Both archive queries now carry `high_filter_rejection` because they used the owner index. Both shared queries used sequential scans. The legacy `seq_scan_missing_index` label is a prompt to investigate. No alternative index was benchmarked.

### Reuse this checkout

From the dbcheck root with Docker running, use the existing local config, flows and archive.

~~~powershell
python -m dbcheck.cli run --repo ../dbcheck-linkding --json
python -m dbcheck.cli verify --repo ../dbcheck-linkding --id pagination_overlap_fab72664
~~~

Both commands should exit 1 on the unmodified release. The integration test expects that result and checks the corrected control.

~~~powershell
$env:DBCHECK_LINKDING = "1"
python -m pytest -q tests/test_linkding_cli.py
~~~

For a new checkout, follow the clone and dependency steps below first, then run `python experiments/linkding/prepare.py` once. [prepare.py](prepare.py) writes the local config, runs init and saves the five reusable checks with a synthetic token. Keep those generated files local. Use only trusted commands. The fixture executes on the host and uses [Linkding's ORM](target.py) to populate the marked template via `seed.customSeedCommand`. Generic COPY still assumes empty tables. This adapter supplies the application-specific data and authentication.

The new reusable check requires a stable GET list, numeric offsets and a unique ID per item. The default attack is `{"mode":"pagination"}`. Configure `resultsPath`, `identity`, `limitParam`, `offsetParam`, `pageSize` or `maxPages` for other APIs. The checker repeats only when it observes overlap. An identical repeat confirms the finding. Changing sequences are treated as flaky. Malformed responses, ignored paging or insufficient data interrupt the check. This detector cannot identify omissions that cause no repeated IDs.

## Original field test before CLI support


**A client paging through a static bookmark collection received duplicates and missed records.** With 10 results per page, the first 198 positions contained 87 distinct bookmarks. The database still contained all 198. The performance suite raised no alert on that endpoint.

This is an independent local reproduction on [Linkding v1.47.0](https://github.com/sissbruecker/linkding/tree/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f), a self-hosted Django bookmark manager. The [GitHub repository](https://github.com/sissbruecker/linkding) had 11,561 stars when checked. Stars measure interest. I have no verified deployment or active-user count. No production data or hosted instance was involved.

### What ran

- The target was the published release at commit 24b5ad6, with its original migrations, API, serializers, ORM and PostgreSQL 16.16. The adapter translated database environment variables and ran Django's local server. No tracked Linkding files changed.
- The fixture created 2,000 accounts, 60,000 bookmarks and 40,000 bookmark-tag links. One account owned 20,000 bookmarks. I used one authenticated client, so the results describe data volume and query behavior, not concurrent capacity.
- I ran dbcheck at ced0131. The [experiment](run.py) and [Django adapter](target.py) are separate from the detector. [Observations](observations.json) include finding IDs, PostgreSQL plan excerpts, indexes and ordered result IDs. The synthetic API token is excluded.
- The test used a dedicated container on 127.0.0.1 port 55433. I dropped its managed databases and stopped that container after the run. The demo container stayed up.

### Where the default workflow failed

With the migration command configured, init found 21 tables and zero routes. It missed Django REST Framework's [router registrations](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/bookmarks/api/routes.py). The generated brief then instructed the reader to avoid endpoints absent from the empty list.

I supplied four real GET routes. The stock run stopped on the first COPY row for django_content_type because Django had already created ID 1. It sent no HTTP probes. [Scale generation](../../dbcheck/seed/scale_gen.py) assigns integer identifiers starting at one. Changing the starting ID alone would leave authentication, user profiles and other relationships unresolved.

To evaluate detection separately, I used the Django ORM to populate a fresh, migrated database and called [run_s2_scale_explain](../../dbcheck/suites/s2_scale_explain.py) unchanged. The four alerts below came from that run. The normal CLI did not finish. S1, S3 and S4 were outside this read-only workload.

### Checking the detector independently

I captured SQL through Django's CaptureQueriesContext on separate requests. I reran the captured bookmark SELECTs with PostgreSQL EXPLAIN ANALYZE and inspected pg_indexes. These checks used neither dbcheck's SQL counters nor its plan parser.

| GET route | Django queries at 5 / 50 results | dbcheck alerts | Independent verdict |
|---|---:|---:|---|
| /api/bookmarks/ | 6 / 6 | 0 | Query count stayed flat. Pagination failed the separate ID check. |
| /api/bookmarks/archived/ | 6 / 6 | 2 | Both queries used the owner index. PostgreSQL filtered 19,801 of 20,000 candidates. The sequential-scan label was wrong. |
| /api/bookmarks/shared/ | 6 / 6 | 2 | Both queries sequentially scanned 60,000 bookmarks and filtered 58,378. The scan was real. An index benefit remains untested. |
| /api/tags/ | 4 / 4 | 0 | Both page sizes returned the requested number with constant query count. |

Each flagged route issued a count and a page query. Four alerts describe two access patterns. The [plan classifier](../../dbcheck/suites/s2_scale_explain.py) assigns seq_scan_missing_index to every flagged node except disk spills. The [extractor](../../dbcheck/analyze/explain_extract.py) also flags high filtering on indexed scans. This explains the mismatch. No candidate index was created or benchmarked. The data does not establish four missing indexes.

The flat counts agree with the [list serializer](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/bookmarks/api/serializers.py#L24-L29), which fetches tags for the page together. I found no N+1 behavior on these paths.

### The missed correctness bug

The [API](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/docs/src/content/docs/api.md#L36-L37) supports limit and offset. I modeled a batch import by assigning the newest 200 personal bookmarks the same timestamp. Two were archived, leaving 198 eligible. I queried PostgreSQL directly for their IDs, then read consecutive HTTP pages without any writes. I counted exactly 198 positions, trimming the last page to exclude older records.

| Page size | Distinct eligible IDs returned | Eligible IDs absent from first 198 positions |
|---:|---:|---:|
| 10 | 87 | 111 |
| 20 | 88 | 110 |
| 50 | 92 | 106 |

Two sweeps returned identical ID sequences at each size. At size 10, pages one and two shared seven IDs. For example, bookmark 19809 appeared in both. No records were deleted. This can affect exports or synchronization clients that rely on consecutive pages.

The [default sort](https://github.com/sissbruecker/linkding/blob/24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f/bookmarks/queries.py#L299-L309) orders only by date_added descending. The captured SQL confirmed no unique secondary key. Tied rows can change places as LIMIT and OFFSET change. The exact overlap depends on the data and plan. S2 varies the limit to count queries, but never compares result IDs across offsets. This check is outside its current contract.

### Decision for the next iteration

I recommend making the default workflow accept an application-owned seed command first. That would let this fixture run through the normal CLI and archive path. Then separate observed plan types from proposed fixes and evaluate an optional pagination check with an explicit ID field and a stable dataset. That check should include both tied and unique timestamps. No changes to dbcheck or Linkding were made in response to these findings.

### Reproduction on this Windows machine

Use the existing editable dbcheck installation in conda base. The sibling checkout uses a separate Python 3.13 environment because its dependencies differ. From the dbcheck root, the initial setup was:

~~~powershell
git clone --depth 1 --branch v1.47.0 https://github.com/sissbruecker/linkding.git ../dbcheck-linkding
Push-Location ../dbcheck-linkding
New-Item -ItemType Directory -Force data
uv sync --frozen --no-dev --no-install-package uwsgi --python C:/Users/manth/anaconda3/python.exe
uv pip install "psycopg[binary]==3.3.11"
Pop-Location
~~~

The following historical commands reproduce the old experiment only in a separate clean checkout without the new config and flows. They are unnecessary for the CLI regression above.

~~~powershell
python experiments/linkding/run.py --stock
python experiments/linkding/run.py
~~~

The first command prints the nested CLI's result, including the expected seeding failure. Its wrapper can exit successfully even when the nested CLI fails. The second writes local s2.json, django.json and pages.json under experiments/linkding/.dbcheck. The stock command leaves its generated brief and can leave templates after failure. The second command drops its own temporary database. The committed observation file records this run separately.
