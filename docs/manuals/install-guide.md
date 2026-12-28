# Install guide

For whoever deploys the server. This guide gets a stack running and through first-time
setup. Every setting is explained in [installation.md](../installation.md), and the
step-by-step commands for a server outside CI are in [local deployment guide](../local deployment guide).

## What you need

- **A Linux server** (or anything that runs Docker) with Docker Engine and the Compose
  plugin (v2.20 or later). About 6 GB of memory and 4 to 6 CPU cores suit a regional
  group, with the APRS monitor. More memory if you load the local TIGER geocoder.
- **Disk:** a few GB for the database. The FCC license data adds about 300 MB
  (amateur) and 175 MB (GMRS). The TIGER geocoder adds 1 to 8 GB per state.
- **A reverse proxy** you already run (nginx, Nginx Proxy Manager, Caddy, Traefik,
  Pangolin) for TLS. The stack doesn't include one.
- **Two host names,** for example `spotter.example.org` (public) and
  `spotter-admin.example.org` (admin). The admin site must not be open to the internet:
  publish it only through a VPN, an SSH tunnel or a proxy route with its own
  authentication.
- **An email address or web page** for the NWS's User-Agent rule. Alerts aren't fetched
  until it's set.

## What gets deployed

![Services in the stack](diagrams/architecture.png)

| Service | What it does |
|---|---|
| `web` | The public site: map, reports, nets, profiles |
| `admin` | Config, Data admin and the setup wizard; bound to `127.0.0.1` by default |
| `worker`, `beat` | Background jobs and their schedule: polling, Slack, maps, FCC data, geocoding |
| `nwws` | The NWWS-OI listener; idle until turned on |
| `keys` | One-shot: makes the secret key, encryption key and the database and Redis passwords |
| `migrate` | One-shot: the app's database login, migrations, the setup code |
| `db` | PostgreSQL 19 with PostGIS 3.7 and the TIGER geocoder (the stack's own image) |
| `redis` | Background job queue and cache |
| APRS services | Optional (`COMPOSE_PROFILES=aprs`): a receive-only APRS-IS monitor |
| `tiger-setup` | Optional (`COMPOSE_PROFILES=tiger`): a local address geocoder |

## Deploying

There are two ways in:

- **GitLab CI/CD** (how dev and production are deployed): a merge request pipeline
  deploys to dev, and a `vX.Y.Z` tag deploys to production. The env file is the GitLab
  `ENV_FILE` variable, scoped per environment. See *CI/CD* in
  [installation.md](../installation.md#one-time-gitlab--runner-setup) for the runner setup.
- **By hand, on any Docker host,** with `docker-compose.deploy.yml` and a published image.
  Follow [local deployment guide](../local deployment guide). In short:

```sh
mkdir storm-spotter-suite && cd storm-spotter-suite
# Copy docker-compose.deploy.yml and .env.example from the repository, then:
cp .env.example .env
# In .env set APP_IMAGE and DB_IMAGE, the ports and binds, and COMPOSE_PROFILES if you want
# APRS. Leave DJANGO_SECRET_KEY, POSTGRES_PASSWORD and FIELD_ENCRYPTION_KEY blank: the
# keys service generates them. Leave DJANGO_SUPERUSER_* blank to use the setup wizard.
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml pull
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml up -d --wait
```

Then point your reverse proxy at the public port (default 8000) and, through a protected
route, the admin port (default `127.0.0.1:8001`). With TLS at the proxy, the wizard's
first step sets the proxy options for you.

## First-time setup

A new stack opens in **setup mode**. The public site answers "Storm Spotter Suite is being
set up" (HTTP 503), and every admin page leads to the wizard at `/setup/`.

![Setup wizard steps](diagrams/setup-flow.png)

### 1. Get the setup code

The code is printed in a box headed `FIRST-TIME SETUP` in the `migrate` and `admin` logs:

```sh
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml logs migrate admin \
  | grep -A1 "FIRST-TIME SETUP"
```

It's also saved in the `keys` volume as `setup-code`. It works once. Capitals, spaces
and dashes don't matter. After 10 wrong tries from one address in an hour (or 50 in all),
the page refuses for the rest of the hour. A code unused for 24 hours is replaced at the
next start.

### 2. Enter it on the admin site

Open the admin site's `/setup/` page and type the code.

![Entering the setup code](images/setup-code.png)

### 3. The essential settings

Each step saves as you go. The list at the top links to every step.

1. **Site addresses:** the public and admin addresses, whether they're behind an HTTPS
   proxy, and the site's time zone. Allowed host names, trusted origins and proxy
   settings are worked out from these.

   ![Site addresses](images/setup-site.png)

2. **First administrator:** your own account, a superuser. You stay signed in as it for
   the rest of the wizard.

   ![First administrator](images/setup-admin.png)

3. **Database administrator** (optional): a PostgreSQL superuser login for whoever looks
   after the database. The app never uses it and doesn't keep its password, so save the
   suggested one before you go on.

   ![Database administrator](images/setup-dba.png)

4. **Email** (optional): the SMTP server for password resets and email checks, with a test
   button.

   ![Email](images/setup-email.png)

5. **NWS contact:** the address or page for the NWS User-Agent rule.

   ![NWS contact](images/setup-nws.png)

### 4. The guided tour of Config

Steps 6 to 15 show the real Config sections inside the wizard, in a sensible order: people
and accounts, your NWS offices, weather data, Slack alerts, sign-in, distress calls and the
API, storm reports and photos, organizations and nets, the map, and place lists. Each
section has a short explanation and its own Save button, and you come back to the wizard
after saving. Skip anything you don't need yet. The
[Configuration guide](configuration-guide.md) walks through every step.

![A guide step: your NWS offices](images/setup-cwas.png)

### 5. Open the site

The last step, **Open the site**, retires the code and opens the public site.

### Running the wizard again

A signed-in superuser can open **App Config → Setup wizard** at any time, to change the
essentials or add another administrator or DBA login. It first asks you to confirm it's
you: your password, or for an account that signs in with Slack, Google or Microsoft,
signing in with it again.

![Confirming it's you before a rerun](images/setup-reauth.png)

## Checking the install

```sh
curl -s https://spotter.example.org/healthz
# {"status": "ok", "service": "public", "database": "ok", "redis": "ok", "partitions": "ok"}
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml ps
```

`/healthz` answers 503, with the failing check marked `"error"`, when the database or
Redis can't be reached or this month's partitions are missing. Then look at
**Config → Status** on the admin site: it shows each feed, each outside API and the
errors and warnings every service has logged.

## Updating

Pull the new image and start the stack again:

```sh
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml pull
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml up -d --wait
```

Every app container applies any migrations its image has before it starts, so updating
containers one at a time (Dockhand, Watchtower) is safe too. A database on PostgreSQL 18
is moved to 19 by itself the first time the new database image starts. See the
[Operations guide](operations-guide.md#upgrades).

## Next steps

- Take a first backup: the database plus the `keys` and `dbkeys` volumes
  ([Operations guide](operations-guide.md#backups)).
- Finish the Config pages you skipped ([Configuration guide](configuration-guide.md)).
- Give roles to your moderators and net control ([Admin guide](admin-guide.md#accounts-and-roles)).
