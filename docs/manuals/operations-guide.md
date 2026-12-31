# Operations guide

[Backups](#backups) · [Restore a site](#restore-a-site) · [Upgrades](#upgrades) · [Troubleshooting](#troubleshooting)

The examples use this shell alias. Substitute your project name and Compose file
in the alias and the volume names throughout this guide.

```sh
alias sss='docker compose -p storm-spotter-suite -f docker-compose.deploy.yml'
```

Use the same project name every time: the volumes are named after it, so a different name
starts an empty site.

## Architecture

![Services in the stack](diagrams/architecture.png)

- **One application image** runs `web`, `admin`, `worker`, `beat`, `nwws`, `keys` and
  `migrate`. Each container picks its role at start (`docker/entrypoint.sh`).
- **web** (Gunicorn) serves the public site. **admin** serves Config, Data admin and the
  setup wizard from a separate URLconf, bound to `127.0.0.1` by default. They have separate
  session cookies.
- **worker** and **beat** are Celery and its schedule: alert and product polling, Slack
  posts, alert maps, the FCC data, geocoding, cleanup. `CELERY_CONCURRENCY` sets the
  worker's processes (about 75 MB each; 2 or 3 suit a small host).
- **nwws** keeps an XMPP connection to NWWS-OI and posts straight to Slack, handing failures
  to the worker's queue.
- **db** is PostgreSQL 19 + PostGIS 3.7 in the stack's own image (`docker/db`), with the
  TIGER geocoder and address standardizer. **redis** is the Celery broker and cache.
- **Optional profiles:** `aprs` (a receive-only APRS-IS monitor with its own database and
  read-only API) and `tiger` (a local TIGER geocoder database).
- **Settings live in the database** (`core_site_setting`), not the env file, except what's
  needed before the database is reachable. See
  [Settings from the shell](#settings-from-the-shell).

## Keys and passwords

The one-shot `keys` service creates these once, so no one makes them up and they're not in
the env file:

| Where | What |
|---|---|
| `keys` volume | Django secret key, field encryption key, `sss_app`'s and Redis's passwords |
| `dbkeys` volume | the database superuser's (`POSTGRES_USER`) password |

- Both are mounted read-only elsewhere; each file is readable only by the service that
  uses it. `dbkeys` is mounted only where the superuser is needed.
- A value set in the env file (`DJANGO_SECRET_KEY`, `FIELD_ENCRYPTION_KEY`,
  `POSTGRES_PASSWORD`) still wins.
- **Without the encryption key,** stored secrets (Slack tokens, sign-in secrets, the SMTP
  password) can't be read. **Without the secret key,** everyone is signed out. Back up both
  volumes with the database.
- **New passwords:** with the stack up,
  `sss run --rm keys keys rotate && sss up -d --force-recreate`. To move a stack from the env
  file's `POSTGRES_PASSWORD` to a generated one: `keys rotate --adopt`, remove the variable,
  redeploy straight away.

## Database logins

![Database logins](diagrams/db-logins.png)

| Login | What it is | Used by |
|---|---|---|
| `sss_app` | The app's own login. Owns the app's tables (so migrations and partitions work) but isn't a superuser | Every app service |
| `POSTGRES_USER` (`spotter`) | The database's superuser, from the Postgres image | Only `migrate`'s role step, `keys rotate`, APRS and TIGER setup, loading TIGER data, and making a DBA login |
| Your DBA login | A superuser you name in the setup wizard. The app never uses it or keeps its password | You, with `psql` |
| `sss_readonly` | No login; reads every table of the app, now and later | `GRANT sss_readonly TO <login>` for a reporting tool |

- Passwords are sent to Postgres as SCRAM verifiers made in the app, so a password never
  appears in a SQL statement, a server log or `pg_stat_statements`.
- The database accepts only password logins (SCRAM), over the stack's network too.
- `DB_APP_LOGIN=false` keeps every service on the superuser, as before this was added.
- **A migration that needs a superuser** (a new extension, say) must go through
  `migrate`'s role step. Check the app still works as `sss_app` afterwards.

To connect as your DBA login:

```sh
sss exec db psql -U <your DBA login> -d spotter
```

## The database

**Schema:** Django migrations, with hand-written SQL for partitioning, check constraints
and indexes the ORM can't express. The full DDL is
[docs/schema/mvp1-ddl.sql](../schema/mvp1-ddl.sql), and the design and every change are
reviewed round by round in [mvp1-schema-review.md](../schema/mvp1-schema-review.md).

**Partitions:** busy log tables (sign-in events, Slack posts) are partitioned by month.
`ensure_partitions` makes the coming months' partitions at every deploy and on a schedule.
`/healthz` reports `"partitions": "error"` if this month's is missing:
`sss exec admin entrypoint manage ensure_partitions` fixes it.

### PostgreSQL memory budget

For an existing deployment, check that the database service in your Compose file
supports `PG_MEMORY_LIMIT`. Earlier Compose files ignore this setting. Back up the
stack before changing it. For a 12 GiB host, the installer’s half-RAM settings are

```dotenv
PG_MEMORY_LIMIT=6144m
PG_SHARED_BUFFERS=1536MB
PG_EFFECTIVE_CACHE_SIZE=4608MB
```

Set these in `.env` and run `sss up -d --wait` during a maintenance window.
The database restarts. Verify the limit with `docker stats --no-stream`.
To restore the defaults, remove all three overrides and run the same command.
Leave `work_mem` unchanged unless you have measured query concurrency.

Check memory across all services during busy periods. On a 12 GiB host the 6 GiB
database cap leaves 6 GiB for everything else, including the OS. By default the
web and admin sites each run three processes, the APRS API runs two and Celery
starts one worker process per CPU. On a host with many CPUs and limited RAM,
review `CELERY_CONCURRENCY`, `WEB_CONCURRENCY` and `APRS_API_WORKERS` before
increasing the database limit.

With the APRS worker enabled, the host needs at least 8 GB of RAM. We recommend 12 GB or more.
These figures cover the whole stack. Use `PG_*` variables to adjust the PostgreSQL defaults.

| Setting | Default | Env |
|---|---|---|
| Database container limit | Uncapped | `PG_MEMORY_LIMIT` |
| `shared_buffers` | 512MB | `PG_SHARED_BUFFERS` |
| `effective_cache_size` | 1536MB | `PG_EFFECTIVE_CACHE_SIZE` |
| `work_mem` | 16MB | `PG_WORK_MEM` |
| `maintenance_work_mem` / `autovacuum_work_mem` | 128MB / 64MB | `PG_MAINTENANCE_WORK_MEM` / `PG_AUTOVACUUM_WORK_MEM` |
| `max_wal_size` / `checkpoint_timeout` | 2GB / 15min | `PG_MAX_WAL_SIZE` / `PG_CHECKPOINT_TIMEOUT` |
| `random_page_cost` | 1.1 (SSD; use 4 on spinning disks) | `PG_RANDOM_PAGE_COST` |
| `max_parallel_workers` | 4 | `PG_MAX_PARALLEL_WORKERS` |
| `log_min_duration_statement` | 1000 ms | `PG_LOG_SLOW_MS` |

`pg_stat_statements` is loaded. The statements taking the most time:

```sh
sss exec db psql -U spotter -d spotter -c \
  "SELECT round(total_exec_time) AS ms, calls, round(mean_exec_time::numeric, 1) AS mean_ms,
          left(query, 100) AS query
   FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 20"
```

**APRS data** is in unlogged tables in its own database: it doesn't add WAL, it comes back
empty after a crash and refills within minutes. Leave it out of backups.

## Settings from the shell

```sh
sss exec admin entrypoint manage config list [--group TEXT]   # every setting and where it comes from
sss exec admin entrypoint manage config get NAME
sss exec admin entrypoint manage config set NAME VALUE         # or --prompt for a secret
sss exec admin entrypoint manage config unset NAME             # back to the env file or default
sss exec admin entrypoint manage config history [NAME] [-n 20]
```

The values are plain rows in `core_site_setting` (keys `conf.<NAME>`, each with a
description). A change made with SQL counts as the newest and applies within a minute.
Every change, from Config, the shell or SQL, is recorded in `core_site_setting_history`
with the database login that made it.

## Backups

Back up together: the database, the `keys` and `dbkeys` volumes, `.env`, and the `media`
volume if photos are kept on disk.

```sh
sss exec -T db pg_dump -U spotter -Fc spotter > spotter-$(date +%F).dump
docker run --rm -v storm-spotter-suite_keys:/k -v "$PWD":/b alpine tar czf /b/keys-$(date +%F).tgz -C /k .
docker run --rm -v storm-spotter-suite_dbkeys:/k -v "$PWD":/b alpine tar czf /b/dbkeys-$(date +%F).tgz -C /k .
docker run --rm -v storm-spotter-suite_media:/m -v "$PWD":/b alpine tar czf /b/media-$(date +%F).tgz -C /m .
chmod 600 keys-*.tgz dbkeys-*.tgz
```

The key archives are as sensitive as passwords: keep them somewhere safe.

### Restore a site

Use a fresh stack. Restore the matching `.env` and both key volumes before starting
services. Replace `YYYY-MM-DD` in the commands with the backup date.

```mermaid
flowchart TD
    A[Restore configuration and both key volumes] --> B[Start the database]
    B --> C[Load the database dump]
    C --> D{Photos stored locally?}
    D -->|Yes| E[Restore the media volume]
    D -->|No| F[Check access to object storage]
    E --> G[Start the stack and check health]
    F --> G
```

1. Restore the keys.
   ```sh
   docker volume create storm-spotter-suite_keys
   docker volume create storm-spotter-suite_dbkeys
   docker run --rm -v storm-spotter-suite_keys:/k -v "$PWD":/b alpine tar xzpf /b/keys-YYYY-MM-DD.tgz --numeric-owner -C /k
   docker run --rm -v storm-spotter-suite_dbkeys:/k -v "$PWD":/b alpine tar xzpf /b/dbkeys-YYYY-MM-DD.tgz --numeric-owner -C /k
   ```
2. Start the database and wait for it to become healthy with `sss up -d --wait db`.
3. Load the dump (`--no-owner` restores as the superuser; the next start hands the tables
   back to `sss_app`):
   ```sh
   sss exec -T db pg_restore -U spotter -d spotter --clean --if-exists --no-owner < spotter-YYYY-MM-DD.dump
   ```
4. For S3, verify access to the original bucket and skip to step 5. For local photos, restore the media archive.
   ```sh
   docker volume create storm-spotter-suite_media
   docker run --rm -v storm-spotter-suite_media:/m -v "$PWD":/b alpine tar xzpf /b/media-YYYY-MM-DD.tgz --numeric-owner -C /m
   ```
5. Run `sss up -d --wait` and [check both sites](install-guide.md#checking-the-install).
   Confirm that an existing account can sign in and view a saved report. A restored site skips setup.

## Upgrades

- **The app:** `sss pull && sss up -d --wait`. Every app container checks at start for
  migrations its image has that the database doesn't, and applies them first (a Postgres
  lock lets one container do it), so updating containers one at a time is safe.
  `AUTO_MIGRATE=false` leaves migrations to the `migrate` service alone.
- **The database image:** on GHCR, match the application channel (`dev` or `latest`).
  The internal GitLab registry also provides `db:19`. CI rebuilds the image when
  the upstream `postgis/postgis:19-3.7` image moves on, or once it's six days old.

See [PostgreSQL 19 image tags](../infrastructure.md#postgresql-19-images).
Take a `pg_dump` before any production upgrade.

## Monitoring

- **`/healthz`** on both sites: database, Redis and partitions. 503 with the failing check
  marked `"error"`.
- **Config → Status:** every feed's last poll and state; the outside APIs over the last hour
  (calls, OK, not modified, 429s, 403s, errors, timeouts, cooldowns); rate limits hit over
  24 hours, 7 and 30 days, including this site's own per-person limits; active alerts; SPC
  products; recent Slack posts.
- **Config → Status → Errors & warnings:** warnings and errors from web, admin, worker, beat
  and nwws, with tracebacks, repeats counted on one row. Secrets (keys, tokens, passwords,
  webhook paths, Authorization headers) are masked before storing. Kept in Redis (the
  newest `ERRORLOG_KEEP`, default 500). It doesn't read the Docker socket, on purpose.
- **Container logs** have everything, INFO included: `sss logs -f web worker nwws`.

![Config → Status](images/config-status.png)

## Outside services and rate limits

The suite keeps outside calls down: it caches what it can, sends ETag and Last-Modified,
takes from NWWS-OI what NWWS-OI carries, and asks SPC only around its scheduled issuances.

- A **429** pauses calls to that API for its Retry-After (60 s if none, at most 15 minutes),
  and the scheduler skips the feeds that use it.
- A **403** from a public feed means its CDN refuses this server's address. Retrying would
  keep the block going, so it pauses 30 minutes, then 1, 2 and up to 4 hours.
- **The FCC** is asked once a day, after 16:00 UTC. If its CDN refuses your server, upload
  the files by hand in Config → FCC ULS Data and set *Get the files* to By hand only.
- **NWWS-OI** logins expire when unused for a long time: the page says *login rejected*;
  ask the NWS to renew it.

## Handy commands

```sh
sss ps                                             # health of every service
sss logs -f web worker                             # follow logs
sss exec admin entrypoint manage createsuperuser   # another administrator
sss exec admin entrypoint manage config list       # settings
sss exec worker entrypoint manage uls_sync --daily # FCC data by hand (--full, --geocode, --file)
sss exec worker entrypoint manage tiger_load TN KY # load TIGER states (profile tiger)
sss exec admin entrypoint manage load_zip_centroids
sss run --rm keys keys rotate && sss up -d --force-recreate
sss down                                           # stop; data stays in the volumes
```

Never run `down -v` unless you mean to delete the database, the keys and the uploads.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Public site says "being set up" (503) | First-time setup isn't finished: get the code from `sss logs migrate admin` |
| `/healthz` 503, `"database": "error"` | `sss logs db`; a failed 18 → 19 move leaves `.pg-upgrade-failed` and its reason in the log |
| No alerts arriving | Config → Status: the NWS contact (User-Agent) must be set, an office selected, and the API not paused |
| Warnings late | Config → Polling → NWWS-OI: connected? The post's *Via* line says which feed it came from |
| Slack posts missing | Status → Recent Slack posts and Errors & warnings; Slack Streams → Verify; a stream turned on only posts changes from then on |
| SPC products stale | Status → Upstream APIs: a 403 means SPC is refusing this server; IEM is the default source |
| 403 CSRF on a form | The site addresses (allowed hosts, trusted origins) and *Behind an HTTPS proxy* in Site settings must match how you reach the site |
| Everyone signed out after a restore | The `keys` volume wasn't restored with the database |
| Stored secrets unreadable | The field encryption key changed; restore the `keys` volume |

## Development and CI

- Merge requests deploy to internal dev. Protected `main` pushes publish both images to
  GHCR as `dev` after checks pass. Protected `vX.Y.Z` tags publish `latest` after checks pass.
  The production deployment is a separate manual job. GitLab retains versioned images.
- **After changing `docker/db`,** set `DB_IMAGE` in `.gitlab-ci.yml` to the tag
  `tests/test_db_image.py` asks for.
- **Database changes** update [mvp1-ddl.sql](../schema/mvp1-ddl.sql) and add a round to
  [mvp1-schema-review.md](../schema/mvp1-schema-review.md).
- Set the GitLab project variables below before running CI. Use the default environment
  scope so GitLab can select a runner before a job starts.

| Setting | Development | Production |
|---|---|---|
| Runner tag | `SSS_DEV_RUNNER` | `SSS_PRODUCTION_RUNNER` |
| Public host port | `SSS_DEV_PORT` | `SSS_PRODUCTION_PORT` |
| Admin host port | `SSS_DEV_ADMIN_PORT` | `SSS_PRODUCTION_ADMIN_PORT` |
| Environment URL | `SSS_DEV_URL` | `SSS_PRODUCTION_URL` |

The development runner also handles lint, tests and image builds. Its tag must be
available to merge request pipelines. Keep deployment secrets in the separate
environment-scoped file variables.

### GitHub Container Registry

Store the following as masked, protected GitLab project variables with expansion disabled.
Use separate GitHub classic tokens owned by the package administrator.

| Variable | Environment scope | Permissions |
|---|---|---|
| `GHCR_PUBLISH_TOKEN` | `ghcr/publish` | `read:packages`, `write:packages` |
| `GHCR_CLEANUP_TOKEN` | `ghcr/cleanup` | `read:packages`, `delete:packages` |

After the first push, make both container packages public in GitHub and check anonymous
pulls. Renew the tokens before expiration.

Schedule a daily pipeline on protected `main` with `GHCR_MAINTENANCE=1`. Review the
preview log before adding `GHCR_APPLY_CLEANUP=1` to that schedule. Remove the second
variable to return to preview mode. The job checks the two packages listed in the
[install guide](install-guide.md#deploying). It keeps tagged images and their platform
manifests and skips versions updated within 24 hours. Publishing and cleanup share
a GitLab resource lock. Avoid changing tags manually while cleanup runs.

### Preparing a release

1. Update the version in `pyproject.toml` and run `uv lock`. Record the same version,
   date and any compatibility or migration steps in the [release notes](../../CHANGELOG.md).
2. Merge the tested changes. Check the main pipeline and install the public `dev`
   images on a clean host. Verify setup, both health endpoints and a restart.
3. Tag only the approved main commit with a protected `vMAJOR.MINOR.PATCH` tag.
   When the tag reaches GitHub, its release workflow publishes the matching changelog
   entry. Check that the release appears. Verify both `latest` images through anonymous
   pulls and record their digests and the commit in the GitLab release. Never move a tag.
4. To deploy that version to production, verify the target host, configuration, backups
   and recovery plan. Run **deploy-release** on that tag's pipeline. It uses the
   versioned GitLab images and runs migrations. Check the job result and both health
   endpoints separately, since the optional job does not gate publication.
