# Installation

Storm Spotter Suite ships as a Docker Compose stack. It runs anywhere Docker runs (Linux, Windows, macOS).

## Requirements

- Docker Engine with the Compose plugin (`docker compose`, v2.20+)
- A reverse proxy you already run (Caddy, Traefik, nginx, etc.) for TLS and public routing. The stack doesn't include one; it only publishes ports.
- No local Python is needed to run the app. For development without Docker, use Python 3.13 and [uv](https://docs.astral.sh/uv/), with GDAL installed for GeoDjango.

## What's in the stack

| Service | Purpose | Published port |
|---|---|---|
| `web` | Public map app (spotters, net control) | `PUBLIC_BIND:HOST_PORT`, default `0.0.0.0:8000` |
| `admin` | Admin control panel, a separate service (FR-111) | `ADMIN_BIND:ADMIN_HOST_PORT`, default **`127.0.0.1`**`:8001` |
| `worker` / `beat` | Celery background jobs and their scheduler (NWS polling, etc.) | none |
| `migrate` | One-shot: applies database migrations, then exits. `web`, `admin`, `worker` and `beat` wait for it. | none |
| `db` | PostgreSQL 17 + PostGIS | none (internal only) |
| `redis` | Celery broker | none (internal only) |

`web`, `admin`, `worker`, `beat` and `migrate` all run from **one application image** and share the same database.

## Local Installation

```
git clone https://example.org/example/storm-spotter-suite.git
cd storm-spotter-suite
cp .env.example .env
# Edit .env: at minimum set DJANGO_SECRET_KEY and POSTGRES_PASSWORD.
docker compose up --build
```

`docker-compose.yml` is for local development: it builds the image from source and bind-mounts `src/`, so code changes reload without a rebuild. Deployed environments use `docker-compose.deploy.yml` instead (see CI/CD below).

### First administrator account

Either:

- **Bootstrap from the env file (no shell needed):** set `DJANGO_SUPERUSER_USERNAME` and `DJANGO_SUPERUSER_PASSWORD` (optionally `DJANGO_SUPERUSER_EMAIL`) in `.env`, or in a deployed environment's `ENV_FILE`. On the next start or deploy, the `migrate` service creates that superuser, but **only if the database has no superuser yet**. After that the variables are ignored: no second account and no password changes. The password must pass the normal password rules, or the deploy fails with the reason. After your first login, change the password in the admin panel and remove `DJANGO_SUPERUSER_PASSWORD` from the env file.
- **Or interactively:** `docker compose exec admin entrypoint manage createsuperuser`

## Configuration

All configuration is in `.env`. See [.env.example](../.env.example) for every variable and what it does. `.env` is git-ignored and must never be committed.

| Variable | Notes |
|---|---|
| `DJANGO_SECRET_KEY` | Required. Generate with `python3 -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `POSTGRES_PASSWORD` | Required. |
| `DJANGO_ALLOWED_HOSTS` | The hostname(s) your proxy forwards, comma-separated |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | e.g. `https://spotter.example.org` |
| `DJANGO_BEHIND_TLS_PROXY` | `true` when your proxy terminates TLS and sends `X-Forwarded-Proto` |
| `DJANGO_ALLOW_HTTP_FROM_LOCAL` / `DJANGO_LOCAL_NETWORKS` | With the proxy flag on, cookies are HTTPS-only, so logging in directly over `http://<server-ip>:<port>` fails. Set `true` to allow plain HTTP from the listed networks (default: private + loopback ranges) while proxied HTTPS stays HTTPS-only. That traffic is unencrypted, so use it on trusted dev/lab networks, not production. |
| `PUBLIC_BASE_URL` | Public URL of the app, used for links in Slack posts. In Slack **webhook** mode it must also be reachable from the internet, because Slack fetches map images from it. The preferred bot-token mode uploads images directly. |
| `ADMIN_BIND` | Leave as `127.0.0.1` unless you deliberately expose the admin panel through a VPN or internal proxy |

### Reverse proxy

Point your proxy at `HOST_PORT` for the public app. Keep the admin panel (`ADMIN_HOST_PORT`) off the public internet. Reach it over SSH tunnel, VPN or an internal-only proxy route.

## CI/CD (GitLab)

[.gitlab-ci.yml](../.gitlab-ci.yml) follows the same model as example and the `pipeline templates` snippets.

**When pipelines run:** only for **merge request** pipelines (→ dev) and **`vX.Y.Z` tag** pushes (→ production). A plain push to a branch, including `main`, creates no pipeline.

| Stage | Job(s) | What it does |
|---|---|---|
| lint | `lint` | `ruff check` and `ruff format --check` |
| test | `test`, `sast`, `secret_detection` | pytest against PostGIS + Redis service containers, a missing-migration check, and GitLab's SAST / Secret Detection |
| build | `build-dev` (MRs) / `build-release` (tags) | Builds `docker/Dockerfile` with Docker-in-Docker and pushes `:<sha>` plus `:dev` (MRs) or `:vX.Y.Z` + `:latest` (tags) |
| deploy | `deploy-dev` (MRs) / `deploy-release` (tags) | `docker compose -f docker-compose.deploy.yml pull` then `up -d --wait` against the runner host's Docker daemon. The job fails if any service isn't healthy within 3 minutes. |
| deploy | `stop-dev` (manual) | `docker compose down` for the dev stack. Volumes (database, media) are kept. |

| Environment | Runner tag | Compose project | Public / admin port |
|---|---|---|---|
| dev | `dev-runner` (10.0.1.111) | `storm-spotter-suite-dev` | 8000 / 8001 |

Dev is published through the Pangolin reverse proxy: public app at `https://example.org` (→ 10.0.1.111:8000), admin at `https://example.org` (→ 10.0.1.111:8001). For the proxy to reach the admin port, the dev `ENV_FILE` sets `ADMIN_BIND=0.0.0.0`; put authentication on the admin resource in the proxy, since that bypasses the default localhost-only binding (FR-111).
| production | `release-runner` | `storm-spotter-suite-production` | 9000 / 9001 |

Dev is one shared stack: the latest MR pipeline wins. Each environment is its own compose project, so its database and media volumes persist across redeploys and never mix with the other environment's. Change the ports in the `deploy-dev` / `deploy-release` job variables if they collide with something else on those hosts.

### One-time GitLab / runner setup

1. **Container Registry** enabled for the project.
2. **Runners** `dev-runner` and `release-runner` available to the project, set up as in `pipeline templates`:
   - `privileged = true` (Docker-in-Docker builds run on `dev-runner`)
   - host Docker socket mounted at **`/var/run/docker-host.sock`** (not `/var/run/docker.sock`) in `config.toml`:
     ```toml
     [runners.docker]
       volumes = ["/var/run/docker.sock:/var/run/docker-host.sock", "/cache"]
     ```
3. **`ENV_FILE` CI/CD variable**, type **File**, two entries (Settings → CI/CD → Variables). Start each from [.env.example](../.env.example) with real values:
   - Environment scope **`dev`**: *not* Protected (MR pipelines run on unprotected refs).
   - Environment scope **`production`**: Protected. (A multi-line File variable can't be masked, so it isn't; Protected is what keeps it out of non-release pipelines.)
4. **Protected tags**: add a `v*` pattern (Settings → Repository → Protected tags), so release pipelines can read the production `ENV_FILE`.

Releasing to production: create and push a tag such as `v0.1.0` from `main`.

## Verifying the Install

```
curl http://localhost:8000/healthz      # {"status": "ok", "service": "public", "database": "ok", "redis": "ok"}
curl http://127.0.0.1:8001/healthz      # same, with "service": "admin"
docker compose ps                       # web and admin show (healthy)
```

`/healthz` returns HTTP 503 with the failing check marked `"error"` if the database or Redis can't be reached.

## Running tests without Docker

Tests need a reachable PostGIS and Redis (the stack's own `db`/`redis` don't publish ports). Point `POSTGRES_HOST`, `POSTGRES_PASSWORD` and `REDIS_URL` at them:

```
uv sync
POSTGRES_HOST=localhost POSTGRES_PASSWORD=... REDIS_URL=redis://localhost:6379/0 uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Recommended Tooling

Not required — the app itself is editor-agnostic — but if you're using [VS Code](https://code.visualstudio.com/), opening this repo will prompt you to install a few recommended extensions (defined in [.vscode/extensions.json](../.vscode/extensions.json)):

- **[GitLab Workflow](https://marketplace.visualstudio.com/items?itemName=GitLab.gitlab-workflow)** — this project is hosted on GitLab; lets you work with issues/MRs/CI pipelines from the editor
- **[Python](https://marketplace.visualstudio.com/items?itemName=ms-python.python)** — the project's language (see [requirements.md](requirements.md), Technology Stack)
- **[Docker](https://marketplace.visualstudio.com/items?itemName=ms-azuretools.vscode-docker)** and **[Dev Containers](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers)** — matches the project's Docker-first deployment model

If you use a different editor, that's fine — there's nothing VS Code-specific about the app itself.
