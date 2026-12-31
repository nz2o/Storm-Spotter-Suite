# Keys, database logins, and PostgreSQL tuning

[Manuals](manuals/README.md) · [Installation](installation.md)

## Generated keys and passwords

The `keys` service runs first and creates these, once:
- in the stack's private `keys` volume: the Django secret key, the field encryption key and the Redis password;
- in a second volume, `dbkeys`: the password of the database's superuser (`POSTGRES_USER`).

No one has to make them up, and they're not in the env file. Both volumes are mounted read-only everywhere else, and each file can be read only by the service that uses it. `dbkeys` is mounted only where the superuser is needed (see *Database logins*).

- **The env file still wins:** a stack that sets `DJANGO_SECRET_KEY`, `FIELD_ENCRYPTION_KEY` or `POSTGRES_PASSWORD` there keeps using those.
- **The database password** is set when the database is first created, from the file. An existing database keeps the password it has. The database accepts only password logins (SCRAM), over the stack's network too.
- **Redis** gets a password, and the app adds it to `REDIS_URL` by itself, as long as the URL points at the stack's own `redis` and has no password of its own.
- **New passwords:** with the stack up, run `docker compose -p <project> -f docker-compose.deploy.yml run --rm keys keys rotate`, then `... up -d --force-recreate`. This changes the passwords of the app's database login, the database superuser (unless the env file sets it) and Redis, and saves them.
- **Moving an existing stack** from the env file's `POSTGRES_PASSWORD` to a generated one: run `keys rotate --adopt`, then remove `POSTGRES_PASSWORD` from the env file and redeploy straight away.
- **Back up the `keys` and `dbkeys` volumes** with the database. Without the encryption key, stored secrets (Slack tokens, the SMTP password) can't be read. Without the secret key, everyone is signed out.

Local development (`docker-compose.yml`) doesn't use generated keys: set `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD` in `.env` as before.

## Database logins

A deploy stack uses separate database logins, so a bug in the app can't take over the database server.

| Login | What it is | Who uses it |
|---|---|---|
| `sss_app` | The app's own login. It **owns the app's tables**, so migrations and new partitions work, but it's **not a superuser**: it can't reach other databases, make logins, read password hashes, or run programs or read files on the database server. | `web`, `beat`, `nwws` and the APRS monitor, for everything; `admin`, `worker` and `migrate` for their normal work |
| `POSTGRES_USER` (`spotter`) | The database's superuser, made by the Postgres image. | Only the steps that need it: `migrate`'s role step, `keys rotate`, the APRS and TIGER setup, loading TIGER data (`worker`), and making a DBA login in the setup wizard (`admin`) |
| your DBA login (optional) | A superuser you name in the setup wizard. | You, with `psql` |
| `sss_readonly` | No login of its own; it can read every table of the app. | `GRANT sss_readonly TO <login>` for a reporting tool |

How it's set up:
- **Every deploy:** the `migrate` service, as the superuser, makes `sss_app` if it's missing, with a generated password saved in the `keys` volume. It hands `sss_app` anything of the app's that the superuser still owns. On an existing stack, the first deploy hands over every table; after that there's only something to hand over if an older image made it. It does the same for the APRS monitor's database, and lets `sss_app` read the TIGER database for geocoding.
- **After that,** every service connects as `sss_app`. Change history (`core_site_setting_history`) shows it as `sss_app`; changes made with `psql` show your own login.
- **Where the superuser's password is:** its file is in `dbkeys`, which `web`, `beat`, `nwws` and the APRS monitor don't mount.
  - On a stack whose env file sets `POSTGRES_PASSWORD`, every container gets that variable. So once `sss_app` is ready, `web`, `beat`, `nwws` and the APRS monitor drop it from their environment as they start.
  - To take it out of the env file altogether, switch the superuser to a generated password: run `keys rotate --adopt`, then remove `POSTGRES_PASSWORD` from the env file and redeploy straight away.
- **Rolling back** to an older image is safe: it connects as the superuser, which can use every table whoever owns it.
- **Turning it off:** `DB_APP_LOGIN=false` in the env file keeps every service on the superuser as before.
- **Stacks without the keys volume** (an older compose file) stay on the superuser. There's nowhere to keep `sss_app`'s password.
- **A database you run yourself:** if `POSTGRES_USER` isn't a superuser, nothing changes.

## Database settings

With the APRS worker enabled, the host needs at least 8 GB of RAM. We recommend 12 GB or more. This is the total for the stack. Override individual PostgreSQL settings using the `PG_*` variables listed in `.env.example`.

| Setting | Default | Env | What it's for |
|---|---|---|---|
| Database container memory | No explicit cap | `PG_MEMORY_LIMIT` | [Optional half-RAM budget](manuals/install-guide.md#postgresql-memory) |
| `shared_buffers` | 512MB | `PG_SHARED_BUFFERS` | PostgreSQL's own cache. The installer uses 25% of the database budget when tuning is enabled |
| `effective_cache_size` | 1536MB | `PG_EFFECTIVE_CACHE_SIZE` | How much the planner may assume is cached (it allocates nothing). The installer estimates 75% of the database budget when tuning is enabled |
| `work_mem` | 16MB | `PG_WORK_MEM` | Per sort or hash. The ULS count bubbles' sort spilled to disk at the stock 4MB |
| `maintenance_work_mem` / `autovacuum_work_mem` | 128MB / 64MB | `PG_MAINTENANCE_WORK_MEM` / `PG_AUTOVACUUM_WORK_MEM` | Index builds and vacuums after FCC loads. The APRS tables vacuum often |
| `max_wal_size` / `checkpoint_timeout` | 2GB / 15min | `PG_MAX_WAL_SIZE` / `PG_CHECKPOINT_TIMEOUT` | Fewer checkpoints during FCC loads (the stock 1GB / 5min checkpointed every few seconds). `max_wal_size` is disk |
| `wal_compression` | lz4 | | Smaller write-ahead log |
| `random_page_cost` | 1.1 | `PG_RANDOM_PAGE_COST` | SSD storage. Use 4 on spinning disks |
| `max_parallel_workers` | 4 | `PG_MAX_PARALLEL_WORKERS` | Leaves cores for the app while a big query runs in parallel |
| `log_min_duration_statement` | 1000 | `PG_LOG_SLOW_MS` | Statements slower than this many ms go to the database log |
| `shared_preload_libraries` | pg_stat_statements | | Query statistics, below |

The container also gets 256 MB of `/dev/shm` (`shm_size`). Docker's 64 MB default can make parallel queries fail with "could not resize shared memory segment". `PG_OOM_SCORE_ADJ=-500` makes the kernel stop an app worker rather than the database if the host runs out of memory. The default is 0, because some LXC hosts don't let containers lower it. If the db container won't start after you set it, set it back.

`CELERY_CONCURRENCY` sets how many background worker processes run (about 75 MB each). Unset, there's one per CPU; 2 or 3 suits a small host.

**Which queries take the time:** `pg_stat_statements` keeps statistics for every statement since the last reset, so you can see what the database spends its time on:

```bash
docker compose -p <project> -f docker-compose.deploy.yml exec db psql -U spotter -d spotter -c \
  "SELECT round(total_exec_time) AS ms, calls, round(mean_exec_time::numeric, 1) AS mean_ms,
          left(query, 100) AS query
   FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 20"
```

`SELECT pg_stat_statements_reset()` starts the counts again.

## PostgreSQL 19 images

For deployments outside CI, set `DB_IMAGE` to the PostgreSQL 19 image in your registry. Use the same setting for a standalone APRS monitor. Back up the database before updating.

| Tag | Moved by | Follows |
|---|---|---|
| `<registry>/<project>/db:dev` | each dev deploy, after tests | whatever dev runs, like the app's `:dev` |
| `<registry>/<project>/db:vX.Y.Z` | release pipeline | version used by the manual production job |
| `<registry>/<project>/db:latest` | each release | the released image, like the app's `:latest` |
| `<registry>/<project>/db:19` (recommended) | each dev deploy and release, after tests | the newest tested build of PostgreSQL 19, with its fixes; a new major version is a deliberate switch to `db:20` |
| `<registry>/<project>/db:19-3.7-<hash>` (`DB_IMAGE` in `.gitlab-ci.yml`) | nothing | pinned |

**Keeping it patched:** CI rebuilds the image from scratch, so it gets current packages, when `postgis/postgis:19-3.7` moves on (PostgreSQL, PostGIS and Debian fixes), or once it's six days old (`REFRESH_DAYS`, for fixes to the packages it adds). Otherwise it's left alone. Checking costs only a manifest lookup, because the runner host keeps the images. Stacks on a moving tag pick up a rebuild on their next pull. The volume stays the same. Starting the stock `postgis/postgis:19-3.7` image on an 18 stack's volume would start an empty database beside the old one. It also lacks the TIGER geocoder.

## Errors and warnings

**Config → Status → Errors & warnings** (a page of its own, next to *Overview*) lists the warnings and errors the web, admin, worker, beat and NWWS-OI services have logged, newest first, including Gunicorn's own messages such as a worker timing out or being killed, so you don't need shell access to the host to see what went wrong.
- **Live:** with *Live* ticked, it refreshes every 5 seconds. It pauses while you have a row open to read its traceback.
- **Events:** below the list, the Events list (ingest paused, streams re-baselined after downtime and so on), also refreshed live. It used to be on *Status → Overview*.
- **Filters:** errors only, or one service.
- **Repeats:** a message that repeats is counted on one row ("×12 since 14:02") rather than filling the list.
- **What's left out:** pages not found and other visitor mistakes (4xx). The APRS monitor runs without Redis, so its state shows under Feeds on *Status → Overview* instead.
- **Secrets are masked** before anything is stored: `DJANGO_SECRET_KEY`, the values of environment variables whose names contain KEY, SECRET, TOKEN or PASSWORD, passwords in URLs, Slack tokens and webhook paths, and `Authorization` headers. Messages can still contain things such as user names and addresses, so the list is admin-only.
- **Where it's kept:** in Redis, the newest `ERRORLOG_KEEP` rows (default 500). **Clear** empties it. Losing Redis only loses this list. The full output, including INFO lines, is still each container's own log (`docker compose logs -f worker`).

The page doesn't read the Docker socket, on purpose: even mounted read-only, the socket gives full control of the host.
