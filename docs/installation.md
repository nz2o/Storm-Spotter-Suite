# Installation

Storm Spotter Suite ships as a Docker Compose stack. It runs anywhere Docker runs (Linux, Windows, macOS).

## Requirements

- Docker Engine with the Compose plugin (`docker compose`, v2.20+)
- A reverse proxy you already run (Caddy, Traefik, nginx, etc.) for TLS and public routing. The stack doesn't include one; it only publishes ports.
- No local Python is needed to run the app. For development without Docker, use Python 3.13 and [uv](https://docs.astral.sh/uv/), with GDAL installed for GeoDjango.

## What's in the stack

| Service | Purpose | Published port |
|---|---|---|
| `web` | Public map app (spotters, net control) | `PUBLIC_BIND:PUBLIC_PORT`, default `0.0.0.0:8000` |
| `admin` | Admin control panel, a separate service (FR-111) | `ADMIN_BIND:ADMIN_PORT`, default **`127.0.0.1`**`:8001` |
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
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

`compose.dev.yaml` builds the image from source and bind-mounts `src/`, so code changes reload without a rebuild.

Create your first administrator account:

```
docker compose exec admin entrypoint manage createsuperuser
```

## Configuration

All configuration is in `.env`. See [.env.example](../.env.example) for every variable and what it does. `.env` is git-ignored and must never be committed.

| Variable | Notes |
|---|---|
| `DJANGO_SECRET_KEY` | Required. Generate with `python3 -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `POSTGRES_PASSWORD` | Required. |
| `DJANGO_ALLOWED_HOSTS` | The hostname(s) your proxy forwards, comma-separated |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | e.g. `https://spotter.example.org` |
| `DJANGO_BEHIND_TLS_PROXY` | `true` when your proxy terminates TLS and sends `X-Forwarded-Proto` |
| `PUBLIC_BASE_URL` | Public URL of the app, used for links in Slack posts. In Slack **webhook** mode it must also be reachable from the internet, because Slack fetches map images from it. The preferred bot-token mode uploads images directly. |
| `ADMIN_BIND` | Leave as `127.0.0.1` unless you deliberately expose the admin panel through a VPN or internal proxy |

### Reverse proxy

Point your proxy at `PUBLIC_PORT` for the public app. Keep the admin panel (`ADMIN_PORT`) off the public internet. Reach it over SSH tunnel, VPN or an internal-only proxy route.

## CI/CD (GitLab → dev server)

[.gitlab-ci.yml](../.gitlab-ci.yml) runs these stages:

1. **lint**: `ruff check` and `ruff format --check`
2. **test**: pytest against PostGIS and Redis service containers, plus a check that no model changes are missing a migration
3. **build** (default branch and tags): builds the image and pushes it to the GitLab Container Registry as `:<short-sha>` and `:dev`
4. **deploy_dev** (default branch): SSHes to the dev server, copies `compose.yaml`, pulls the new image and runs `docker compose up -d --wait`. The job fails if any service doesn't become healthy within 3 minutes.

SAST and Secret Detection run via GitLab's job templates.

### One-time dev server setup

1. Install Docker Engine and the Compose plugin on the dev server, and create a deploy user that can run `docker`.
2. Create the deploy directory (default `~/storm-spotter-suite`). Copy `.env.example` there as `.env` and fill it in. **CI never writes `.env`**; it lives only on the server.
3. In GitLab, enable the project's **Container Registry**.
4. Create a **deploy token** named exactly `gitlab-deploy-token` with the `read_registry` scope (Settings → Repository → Deploy tokens). GitLab then exposes it to jobs automatically as `CI_DEPLOY_USER` / `CI_DEPLOY_PASSWORD`.
5. Add CI/CD variables (Settings → CI/CD → Variables, **protected**):
   - `DEV_HOST`: dev server hostname
   - `DEV_USER`: SSH user
   - `DEV_SSH_KEY` (type **File**): that user's private key
   - `DEV_SSH_KNOWN_HOSTS` (type **File**): output of `ssh-keyscan <DEV_HOST>`
   - `DEV_DEPLOY_DIR` (optional): deploy directory, if not the default

On each deploy, CI writes `image.env` (image name + tag) next to `.env`. To run compose by hand on the server, pass both files:

```
docker compose --env-file .env --env-file image.env ps
```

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
