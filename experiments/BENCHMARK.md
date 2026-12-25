# dbcheck benchmark candidates

Start with listmonk. Keep Linkding and Miniflux as regression controls outside this set. These are proposed experiments. PostgreSQL support is documented, but release-specific compatibility with PostgreSQL 16, setup cost and detector coverage still need live verification. Pin a release and record its SHA before each run.

## First round | Exercise existing checks

| GitHub project | First workload and independent check | Database reference |
|---|---|---|
| [listmonk](https://github.com/knadh/listmonk) | Page through subscribers on overlapping lists. Compare IDs with distinct subscriber IDs in SQL. Check page-number versus offset semantics before configuring the probe. Disable delivery. | [Installation](https://listmonk.app/docs/installation/) |
| [Mealie](https://github.com/mealie-recipes/mealie) | List recipes with many tags and ingredients. Compare SQL statement counts for small and large pages, checking actual returned sizes. | [PostgreSQL setup](https://mealie.io/documentation/getting-started/installation/postgres/) |
| [Gotify](https://github.com/gotify/server) | Read message history while new messages arrive. Check IDs against a fixed high-water mark. A cursor needs different handling from an offset. | [Configuration](https://gotify.net/docs/config) |
| [Healthchecks](https://github.com/healthchecks/healthchecks) | Send parallel success pings for a local check with notifications disabled. Compare accepted pings to stored events within retention limits. | [README](https://github.com/healthchecks/healthchecks/blob/master/README.md) |

## Second round | Test business rules

| GitHub project | First workload and independent check | Database reference |
|---|---|---|
| [Vikunja](https://github.com/go-vikunja/vikunja) | Move tasks between buckets concurrently. Check each task's final bucket and membership within one board view. | [Installation](https://vikunja.io/docs/installing/) |
| [Firefly III](https://github.com/firefly-iii/firefly-iii) | Run concurrent same-currency transfers without fees. Reconcile accepted transactions and both account balances. | [Docker setup](https://github.com/firefly-iii/docs/blob/main/docs/docs/how-to/firefly-iii/installation/docker.md) |
| [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) | Filter multi-tag documents. Compare distinct IDs and totals with SQL after indexing settles. Use synthetic metadata. | [Administration](https://docs.paperless-ngx.com/administration/) |
| [Umami](https://github.com/umami-software/umami) | Send known visits around a timezone boundary. Reconcile daily page views with stored events, allowing for ingestion delay. | [FAQ](https://docs.umami.is/docs/faq) |

## Holdout | Freeze detector changes before testing

| GitHub project | Independent test | Database reference |
|---|---|---|
| [Gitea](https://github.com/go-gitea/gitea) | Page through issues with tied timestamps and several labels. Verify order, membership and query growth. | [Database preparation](https://docs.gitea.com/installation/database-prep/) |
| [PLANKA](https://github.com/plankanban/planka) | Move cards concurrently. Reconcile card membership against persisted lists after the moves settle. | [Compose configuration](https://github.com/plankanban/planka/blob/master/docker-compose.yml) |
| [Outline](https://github.com/outline/outline) | Archive and restore a nested document tree. Compare visible descendants with the documented behavior. | [Requirements](https://docs.getoutline.com/s/hosting/doc/requirements-ULdYnwi4wG) |
| [Saleor](https://github.com/saleor/saleor) | Query nested products and variants over GraphQL. Check query growth and cursor continuity. Treat unsupported GraphQL checks as coverage gaps. | [Configuration](https://docs.saleor.io/setup/configuration) |

## Scoring

Use local disposable databases, synthetic data and disabled external integrations. Record the intended behavior and fixture before seeing detector output. Run the unchanged CLI first. Verify independently using SQL and HTTP, including a clean control. Record setup failures and unsupported probes separately from passes. Count independently confirmed findings by root cause. Estimate missed defects only where an independent check establishes ground truth.

Measure onboarding tokens once and per-run tokens separately, including failures, retries and report reading. Compare with an AI-only investigation on the same task, model and data. Record human setup time too. Freeze the engine and shared flow patterns before the final four. An app used to tune the detector becomes a regression case and needs a new holdout.
