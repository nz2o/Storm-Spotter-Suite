# Installation

Choose the instructions for your environment.

- **Try the public images** — Use the [Docker quick start](../README.md#start-with-docker) for automatic LAN access or append `--local-only` for loopback.
- **Choose services** — The installer includes APRS by default. [Add TIGER or skip APRS](manuals/install-guide.md#aprs-and-tiger) on either channel.
- **Plan a Raspberry Pi field host that reconnects briefly to sync** — Review the [proposed offline service list](offline.md#what-runs-offline). Offline deployment is still in the backlog.
- **Tune PostgreSQL** — [Limit the database container to half of host RAM](manuals/install-guide.md#postgresql-memory) with `--postgres-half-ram`.
- **Use Proxmox VE** — [Prepare a Docker host in an LXC container](manuals/install-guide.md#proxmox-ve), then run the installer inside it.
- **Connect from another computer** — Use [SSH forwarding](manuals/install-guide.md#connect-to-the-server) or [direct LAN access](manuals/install-guide.md#direct-lan-access).
- **Deploy a server** — Follow the [install guide](manuals/install-guide.md#deploying) to start the published images, connect your reverse proxy, and complete setup. The database image includes PostgreSQL 19 and PostGIS 3.7.
- **Run from source** — Follow [Local installation](#local-installation) to build the stack with Docker Compose.
- **Update an existing server** — [Back up the stack](manuals/operations-guide.md#backups), then follow the [upgrade procedure](manuals/operations-guide.md#upgrades).

## Requirements

- With the APRS worker enabled, the host needs at least 8 GB of RAM. We recommend 12 GB or more. The quick start enables APRS by default.
- Docker Engine with the Compose plugin (`docker compose`, current version)
- For a public deployment, a reverse proxy (Caddy, Traefik, nginx, etc.) for TLS and public routing. The stack doesn't include one; it only publishes ports.
- The public installer uses curl and prebuilt Linux x86-64 images. Only source installs build the app locally.

## Local installation

Clone the public GitHub repository or download and extract its source ZIP. To contribute changes, [fork the repository](../CONTRIBUTING.md#prepare-a-change) first. Run these commands from the directory containing `docker-compose.yml`.

```sh
cp .env.example .env
# Edit .env: at minimum set DJANGO_SECRET_KEY and POSTGRES_PASSWORD.
docker compose up --build -d
```

`docker-compose.yml` is for local development: it builds the image from source and bind-mounts `src/`, so code changes reload without a rebuild. Deployed environments use `docker-compose.deploy.yml` instead (see CI/CD below). See [Deploying](manuals/install-guide.md#deploying) for manual installation.

For local commands in this guide, use `docker compose`. For a deployed stack, use the same project name and Compose file you used at startup, for example `docker compose -p storm-spotter-suite -f docker-compose.deploy.yml`.

## First administrator account

On a new install, the **first-time setup** wizard creates it (next section). Or, before the first start:

- **Bootstrap from the env file (no shell needed):** set `DJANGO_SUPERUSER_USERNAME` and `DJANGO_SUPERUSER_PASSWORD` (optionally `DJANGO_SUPERUSER_EMAIL`) in `.env`, or in a deployed environment's `ENV_FILE`. On the next start or deploy, the `migrate` service creates that superuser, but **only if the database has no superuser yet**. After that the variables are ignored: no second account and no password changes. The password must pass the normal password rules, or the deploy fails with the reason. After your first login, change the password in the admin panel and remove `DJANGO_SUPERUSER_PASSWORD` from the env file.
- **Or interactively:** `docker compose exec admin entrypoint manage createsuperuser`

An install that already has a superuser, either way, skips the wizard.

### First-time setup

A new stack with no administrator yet opens in **setup mode**:
- The public site answers *"Storm Spotter Suite is being set up"* (HTTP 503) to everyone.
- Every page of the admin site leads to the setup wizard at `/setup/`.

For a local build, look in the migration log.

```sh
docker compose logs migrate | grep -A1 "FIRST-TIME SETUP"
```

For a deployed stack, replace `storm-spotter-suite` with your Compose project name.

```sh
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml logs migrate admin | grep -A1 "FIRST-TIME SETUP"
```

How the code is protected:
- It's 25 characters long. Capitals, spaces and dashes don't matter when you type it.
- On deployed stacks, it's also saved in the `keys` volume as `setup-code`, readable only by the app. The database keeps only a keyed hash of it.
- After 10 wrong codes from one address in an hour, or 50 in all, the page refuses even the right code until the hour is up.
- A code not used within 24 hours is replaced at the next start.
- When setup is finished, the code stops working for good, and the next `migrate` deletes the file.

For the public installer, open the printed setup URL. For a local build, open [the local admin wizard](http://127.0.0.1:8001/setup/) or your protected admin URL. Follow the [illustrated setup steps](manuals/install-guide.md#first-time-setup) to create the administrator, set the site addresses and time zone, and configure the site.

### First sign-in for members

After approval, new members complete [account setup](manuals/user-guide.md#first-sign-in)
on the public site. The same applies to accounts added in Config, Data admin, or
the site setup wizard. Existing approved accounts keep their settings and skip
this walkthrough. Approved members can start it voluntarily from **Profile → Replay account setup**.
Step 4 uses the same map, geocoders, and lookup limits as **Places → Home & Work**.
The normal migration service applies `accounts.0028`. No new environment variables
or services are needed.

## Verify the installation

For a LAN installation, substitute the printed IPv4 address for both loopback
addresses below. Use `docker compose -p storm-spotter-suite -f docker-compose.deploy.yml ps`
to check the deployed stack.

```
curl http://localhost:8000/healthz      # {"status": "ok", "service": "public", "database": "ok", "redis": "ok", "partitions": "ok"}
curl http://127.0.0.1:8001/healthz      # same, with "service": "admin"
docker compose ps                       # web and admin show (healthy)
```

`/healthz` returns HTTP 503 with the failing check marked `"error"` if the database or Redis can't be reached, or this month's partitions are missing. On a new install, until first-time setup is finished, the public site's other pages answer 503 ("being set up") and the admin site's lead to the wizard; `/healthz` works throughout.

For troubleshooting, see [Errors and warnings](infrastructure.md#errors-and-warnings).

## Configuration

Configuration lives in two places:
- **The env file (`.env`)** holds what's needed before the database can be reached or the containers can start: ports and binds, process counts, and the database and Redis logins and keys if you don't use generated ones. See [.env.example](../.env.example). `.env` is git-ignored and must never be committed.
- **Config → Site settings** (superusers only) holds everything else in the table below, from the site's addresses and security options to email and the data sources. Those values are stored in the database.

### Site settings

Every variable in the table below except `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `ADMIN_BIND`, `FIELD_ENCRYPTION_KEY` and `DEV_SEED_CWA` is also a **site setting**. You can set it in the env file as before, or in **Config → Site settings**.
- **Which counts:** whichever was changed most recently. Saving a setting in Config makes that value count. Changing it in the env file later and redeploying makes the env file's value count again. Each setting on the page says where its value comes from: *set here*, *from the env file* or *default*. *Use the env file's value instead* removes the stored value.
- **When it applies:** within a few seconds, in every service, with no restart.
- **Secrets** (the SMTP password) are stored encrypted with `FIELD_ENCRYPTION_KEY` and never shown again; leave the field blank to keep the stored one.
- **You can't lock yourself out:** the page won't save *Allowed host names* without the name you're using it at.
- **For DBAs:** the values are plain rows in `core_site_setting` (keys `conf.<NAME>`, each with a `description`). A change made with SQL counts as the newest and applies within a minute. Every change, whether from Config, the command line or SQL, is recorded in `core_site_setting_history` by a database trigger, with who made it (the app account, or the database login) and the old and new values. Secret values are masked as `***`.
- **From the host shell:** `docker compose exec admin entrypoint manage config list` lists every setting, its value and where it comes from. Also `config get NAME`, `config set NAME VALUE` (or `--prompt` to type a secret without it showing), `config unset NAME` and `config history [NAME]`. Secrets are never printed.

### Env variables

| Variable | Notes |
|---|---|
| `DJANGO_SECRET_KEY` | Generated by the `keys` service if blank (deploy stacks). Otherwise required: generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `POSTGRES_PASSWORD` | The database superuser's password. Generated by the `keys` service if blank (deploy stacks, new databases). Otherwise required. The app itself uses its own login, `sss_app` (see *Database logins*). |
| `DB_APP_LOGIN` | `false` keeps every service on the database's superuser instead of the app's own login, `sss_app` (default `true`; deploy stacks with the keys volume). |
| `DJANGO_ALLOWED_HOSTS` | The hostname(s) your proxy forwards, comma-separated |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | e.g. `https://spotter.example.org` |
| `DJANGO_BEHIND_TLS_PROXY` | `true` when your proxy terminates TLS and sends `X-Forwarded-Proto` |
| `DJANGO_TRUSTED_PROXY_COUNT` | How many of your proxies add to `X-Forwarded-For` (default 1 when `DJANGO_BEHIND_TLS_PROXY` is true, else 0). Limits on failed sign-ins, sign-ups and password resets count per visitor address found this way; without it every visitor would look like the proxy and share one limit. Keep the app's port private (`PUBLIC_BIND=127.0.0.1` or a firewall), or visitors who reach it directly could forge the header |
| `DJANGO_CSP` | Content-Security-Policy: `report` (default) sends it report-only, and anything it would block is logged once an hour under *Config → Status → Errors & warnings*; `enforce` blocks it; `off` sends none. Scripts may come only from the app itself (inline ones carry a per-request nonce); images from any `https:` host (map tiles, radar) |
| `DJANGO_HSTS_SECONDS`, `DJANGO_HSTS_INCLUDE_SUBDOMAINS` | HSTS (HTTPS only, remembered by browsers for that many seconds). Off by default: set it once HTTPS works everywhere, and not if your reverse proxy already sends it |
| `DJANGO_ALLOW_HTTP_FROM_LOCAL` / `DJANGO_LOCAL_NETWORKS` | With the proxy flag on, cookies are HTTPS-only, so logging in directly over `http://<server-ip>:<port>` fails. Set `true` to allow plain HTTP from the listed networks (default: private + loopback ranges) while proxied HTTPS stays HTTPS-only. That traffic is unencrypted, so use it on trusted dev/lab networks, not production. |
| `PUBLIC_BASE_URL` | Public URL of the app, used for links in Slack posts. In Slack **webhook** mode it must also be reachable from the internet, because Slack fetches map images from it. The preferred bot-token mode uploads images directly. |
| `ADMIN_BIND` | The quick start selects a private LAN address. Use `127.0.0.1` for local access or a same-host proxy |
| `NWS_USER_AGENT` | **Required for ingest.** api.weather.gov wants the app name and a contact for whoever runs the deployment, e.g. `storm-spotter-suite (ops@example.org)`. Until it's set, ingest is paused and the admin Status page says so |
| `FIELD_ENCRYPTION_KEY` | **Required to save Slack credentials and the SMTP password** (they're encrypted with it). Generated by the `keys` service if blank (deploy stacks). Otherwise generate one with `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep it stable: changing it makes stored Slack secrets unreadable, so you'd re-enter them |
| `DEV_SEED_CWA` | Dev only: an office code (e.g. `BMX`) to select as primary on deploy, if none is selected yet |
| `ADMIN_BASE_URL` | The admin panel's URL: shown as **Admin panel** in the user menu on the main site to people who can use it (administrators), linked from Slack notices of new account requests, and used to show the sign-in callback URLs to register (Config → Sign-in). Blank = no Admin panel link, and Config → Sign-in uses the URL you view that page at |
| `WEBAUTHN_RP_ID` | Optional. A parent domain shared by the public and admin hosts (e.g. `example.org`), so one passkey works on both. Blank = passkeys are per host. Changing it later invalidates existing passkeys |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `EMAIL_TIMEOUT`, `DEFAULT_FROM_EMAIL` | Outgoing mail for password reset and email verification. Without `EMAIL_HOST`, messages are only written to the log, and two-factor can be turned on without a verified email. `EMAIL_TIMEOUT` is how many seconds to wait on the mail server (default 30) |

For a visual walkthrough, see the [setup wizard diagram](manuals/install-guide.md#first-time-setup)
and the [Site settings screenshot](manuals/configuration-guide.md#settings-and-the-env-file).

## After setup

- Before inviting members, check that **Privacy Policy**, **Disclaimer**, and **Code of Conduct** open from the footer. The **GitHub** link opens the public repository in a new tab.
- Review **Config → Accounts → Privacy requests**. Set a contact and [customize the privacy policy](manuals/admin-guide.md#edit-the-privacy-policy) before inviting members. Database backups include the published override.
- Follow the [configuration guide](manuals/configuration-guide.md) to enable optional services.
- Review [keys and database logins](infrastructure.md) and [back up the database and key volumes](manuals/operations-guide.md#backups).
- See the [manuals and technical references](manuals/README.md) for individual features.

## CI/CD

You can build and run the GitHub source with Docker Compose. The maintainer runs deployments from GitLab.

For published images, see [Deploying](manuals/install-guide.md#deploying). Maintainers
can find the publishing and cleanup settings in the [operations guide](manuals/operations-guide.md#github-container-registry).
