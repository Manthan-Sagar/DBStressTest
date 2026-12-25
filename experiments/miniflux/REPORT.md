# Miniflux field test

**Two CLI runs produced the same two disk-spill alerts. Independent checks confirmed both.** The application returned correct pages during the checks. The tool identified the affected requests but pointed to the wrong query-plan step.

## Setup

[Miniflux 2.3.7](https://github.com/miniflux/v2/tree/61f750bf457f20be6b70cf63183a68f6ebbf97b7) is a Go RSS reader. I built the pinned source with Go 1.27.5, CGO disabled and the noprometheus build tag. No source patches or release linker flags were applied, so the binary displays its default 2.3.x-dev label. The release commit identifies the tested code.

The unchanged dbcheck CLI ran the application's own migrations on a dedicated PostgreSQL 16.16 instance on 127.0.0.1 port 55434. Init found 14 tables and zero routes. I supplied the HTTP paths from [Miniflux's Go registrations](https://github.com/miniflux/v2/blob/61f750bf457f20be6b70cf63183a68f6ebbf97b7/internal/api/api.go) in [prepare.py](prepare.py). Background scheduling was disabled. [target.py](target.py) maps the environment and seeds PostgreSQL, including an API token for a synthetic reader.

The 86,002 rows included 2,000 users, 60,000 entries and 20,000 enclosures. One reader owned 20,000 entries in a single feed, including 1,000 unread entries. The newest 200 entries had identical publication times. Two requests seeing the same 20,000 entries represent two paths to the same query pattern. This was a controlled local workload, with no live user data or production traffic.

## Independent comparison

[The audit](audit.py) used dbcheck only to start the unchanged binary and manage a separate database clone. It sent its own HTTP requests, compared IDs with direct SQL and read PostgreSQL statement and temporary-file logs. For diagnosis it also inspected PostgreSQL JSON plans without the dbcheck parser. The [evidence](observations.json) retains the observations without tokens or user data.

| Check | dbcheck | Independent result |
|---|---|---|
| All entries | Temporary spill | PostgreSQL logged 15,972,008 bytes at both limits 5 and 50. |
| Single feed | Temporary spill | Same file size at both limits. |
| Unread only | No spill | No temporary files for either limit. |
| N+1 | No alert | All, unread and feed used 5, 5 and 6 statements respectively at both limits. |
| Offset pagination | No overlap | At page sizes 10 and 50, all three lists matched the first 200 SQL IDs in exact order. Totals and past-end pages were correct. |
| Two simultaneous star toggles | No lost update alert | A single toggle changed the database flag. All 10 additional pairs returned two 204 responses and restored the original flag. |

Unlike Linkding, Miniflux [uses the entry ID to break ties](https://github.com/miniflux/v2/blob/61f750bf457f20be6b70cf63183a68f6ebbf97b7/internal/api/entry_handlers.go#L149-L160). This gives the pagination detector a clean control in a different language.

## What the detector missed

1. **Plan attribution.** The CLI reported Limit on unknown. PostgreSQL counts child work in parent nodes. Both Limit nodes inherited all 1,951 temporary blocks from their children. WindowAgg wrote those blocks and its children wrote zero. The [entry query](https://github.com/miniflux/v2/blob/61f750bf457f20be6b70cf63183a68f6ebbf97b7/internal/storage/entry_query_builder.go#L284-L328) computes a full result count alongside the page via count(*) OVER(). Raising work_mem from 8 MB to 64 MB only on the audit clone eliminated temporary writes on all three 50-entry requests. This establishes sensitivity to query memory on this fixture. It does not establish a production fix or a latency improvement.
2. **Unmeasured query counts.** The S1 archive shows zero queries for the star endpoint. The server logged one SELECT and three UPDATEs for an individual PUT. S1 populates latency metrics and leaves the query-count field at its default. A missing measurement should be marked unavailable.
3. **Automatic discovery.** Static scanning missed Go's ServeMux routes. The existing declarative flows and custom fixture interface were sufficient to exercise the application.

## Repeat on Windows

With Docker running, an editable dbcheck installation and Go 1.27.5 available, start from the dbcheck root. Use the first block only on a new checkout.

~~~powershell
git clone --depth 1 --branch 2.3.7 https://github.com/miniflux/v2.git ../dbcheck-miniflux
Push-Location ../dbcheck-miniflux
New-Item -ItemType Directory -Force .dbcheck
$env:CGO_ENABLED='0'
go build -p 4 -tags noprometheus -o .dbcheck/miniflux.exe .
Pop-Location
python experiments/miniflux/prepare.py
~~~

For the configured checkout run the following. Exit 1 with a JSON finding packet is expected for this fixture. The audit needs the scale template left by the CLI. Run these commands sequentially.

~~~powershell
python -m dbcheck.cli run --repo ../dbcheck-miniflux --json
python experiments/miniflux/audit.py
~~~

The audit drops its temporary clone. The local generated config, flows, binary and run archives stay in the sibling checkout. Keep the synthetic authentication material local.
