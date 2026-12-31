# Install guide

Use this guide to deploy a server. For a development build, see
[Local installation](../installation.md#local-installation).

## What you need

- **A Linux x86-64 server** with curl, Docker Engine and a current Compose
  plugin. Plan for 4 to 6 CPU cores for a regional group.
- **RAM with the APRS worker enabled** — 8 GB minimum for the whole stack.
  We recommend **12 GB or more**. Allow extra memory for the local TIGER geocoder.
- **Disk:** a few GB for the database. The FCC license data adds about 300 MB
  (amateur) and 175 MB (GMRS). The TIGER geocoder adds 1 to 8 GB per state.
- **For remote access, a reverse proxy** you already run (nginx, Nginx Proxy Manager, Caddy, Traefik,
  Pangolin) for TLS. The stack doesn't include one.
- **For public deployment, two host names,** for example `spotter.example.org` (public) and
  `spotter-admin.example.org` (admin). The admin site must not be open to the internet:
  publish it only through a VPN, an SSH tunnel or a proxy route with its own
  authentication.
- **An email address or web page** for the NWS's User-Agent rule. Alerts aren't fetched
  until it's set.

### Proxmox VE

If you run Proxmox VE, you can use the third-party
[Community Scripts Docker installer](https://community-scripts.org/scripts/docker)
to create an LXC container with Docker.

1. Review the [installer source](https://raw.githubusercontent.com/community-scripts/ProxmoxVE/main/ct/docker.sh),
   then run the recommended command in the **Proxmox VE host shell** on an x86-64 host.
   It requests a Debian container with Docker Compose, 6 CPU cores, 12 GiB of RAM
   and 64 GiB of disk space. For the minimum APRS configuration, set `var_ram="8192"`.

   ```bash
   var_docker_compose='yes' var_docker_socket='l' var_cpu="6" var_ram="12288" var_disk="64" var_os='debian' bash -c "$(curl -fsSL https://raw.githubusercontent.com/community-scripts/ProxmoxVE/main/ct/docker.sh)"
   ```

   The `l` (lowercase L) setting enables Docker’s unauthenticated TCP socket on
   `127.0.0.1:2375` inside the container. Keep it local. If you only need the Unix
   socket, use `var_docker_socket='n'` instead.

2. Open the **new container’s console** and run `docker compose version` to verify Compose.
3. Run the [Storm Spotter Suite quick start](../../README.md#start-with-docker) inside
   that container. Use the printed LXC address in your browser. If the installer
   reports localhost, see [direct LAN access](#direct-lan-access).

## What gets deployed

![Services in the stack](diagrams/architecture.png)

| Service | What it does |
|---|---|
| `web` | The public site: map, reports, nets, profiles |
| `admin` | Config, Data admin and the setup wizard; use port 8001 on the selected address |
| `worker`, `beat` | Background jobs and their schedule: polling, Slack, maps, FCC data, geocoding |
| `nwws` | The NWWS-OI listener; idle until turned on |
| `keys` | One-shot: makes the secret key, encryption key and the database and Redis passwords |
| `migrate` | One-shot: the app's database login, migrations, the setup code |
| `db` | PostgreSQL 19 with PostGIS 3.7 and the TIGER geocoder (the stack's own image) |
| `redis` | Background job queue and cache |
| APRS services | Receive-only APRS-IS monitor included by the installer unless you pass `--no-aprs` |
| `tiger-setup` | Optional (`COMPOSE_PROFILES=tiger`): a local address geocoder |

## Deploying

### New installation

Run the [quick start](../../README.md#start-with-docker) on the Docker host.
No GitHub account, repository clone or local build is required. The installer creates
`storm-spotter-suite/` with a Compose file and a small `.env` for the image names
and network bindings. Docker generates the keys and passwords in named volumes.
Keep those volumes together with your database backups.

Choose `latest` for the current release or `dev` for a tested build of the main
branch. Bash reads the installer from the pipe, so no `chmod` is needed. For an existing
installation, follow [Updating](#updating) instead. Keep both images on the same channel.

### APRS and TIGER

The installer starts the APRS API and listener after `aprs-migrate` finishes.
TIGER stays off unless you request it. To install both, run

```bash
curl -fsSL https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/install.sh | bash -s -- latest --tiger
```

Append these options after `latest` or `dev` in any order. You can also add `--local-only`.

| Services | Installer options | `COMPOSE_PROFILES` value |
|---|---|---|
| APRS (default) | None | `aprs` |
| APRS and TIGER | `--tiger` | `aprs,tiger` |
| TIGER only | `--no-aprs --tiger` | `tiger` |
| Neither | `--no-aprs` | Omit the setting |

For an **existing installation**, edit the single `COMPOSE_PROFILES` entry in
`.env` or add it if missing. To enable both, use `COMPOSE_PROFILES=aprs,tiger`.
Apply the changes from your installation directory.

```sh
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml up -d --wait
```

The `tiger-setup` job prepares the database and exits. Load the states you need in
**Config → FCC ULS Data**. Allow 1 to 8 GB per state.

### PostgreSQL memory

For a fresh install, add `--postgres-half-ram` after `latest` or `dev`. The flag
works with all other installer options. Without it, the installer leaves the
database container uncapped and uses the existing PostgreSQL defaults.

```bash
curl -fsSL https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/install.sh | bash -s -- latest --postgres-half-ram
```

The installer uses the smallest RAM total it can see from Docker, Linux and
the current cgroup hierarchy. In Proxmox, check that the reported budget fits
the Docker LXC. Docker must support memory limits. The installer stops if it
cannot calculate a database budget of at least 1 GiB.

The 8 GB minimum and 12 GB recommendation with APRS apply to the **whole stack**.
If PostgreSQL reaches its cap, the web and admin sites, Celery workers, Redis,
APRS, other services and the operating system share the remaining RAM.

| Total RAM | Database limit | App and system share | Shared buffers | Planner cache estimate |
|---|---|---|---|---|
| 8 GiB | 4 GiB | 4 GiB | 1 GiB | 3 GiB |
| 12 GiB | 6 GiB | 6 GiB | 1.5 GiB | 4.5 GiB |
| 16 GiB | 8 GiB | 8 GiB | 2 GiB | 6 GiB |

The limit covers the whole database container. Docker does not reserve the
memory in advance. The planner estimate allocates no memory. Concurrent queries
and maintenance can still exceed the limit and cause the kernel to kill database
processes. Monitor memory during large imports.

The installer saves fixed values in `.env`. After resizing the host or LXC,
review the [PostgreSQL settings](operations-guide.md#postgresql-memory-budget).

### Manual installation

This example restricts both ports to the Docker host. Use a fresh directory and an
unused Compose project name.

```sh
mkdir storm-spotter-suite && cd storm-spotter-suite
curl -fsSL https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/docker-compose.deploy.yml -o docker-compose.deploy.yml
umask 077
cat > .env <<'EOF'
APP_IMAGE=ghcr.io/nz2o/storm-spotter-suite:latest
DB_IMAGE=ghcr.io/nz2o/storm-spotter-suite/db:latest
PUBLIC_BIND=127.0.0.1
ADMIN_BIND=127.0.0.1
COMPOSE_PROFILES=aprs
EOF
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml pull
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml up -d --wait
```

### Connect to the server

For a new quick start, use the setup URL printed by the installer. It uses the
`ip` command from iproute2 to find a private IPv4 address on the preferred route
and sets both Docker bindings and Django’s allowed hosts. Check that the selected
address is reachable from your browser. Use a DHCP reservation to keep it stable.

For a shared network, a same-host proxy or SSH forwarding, opt out of LAN access
by appending `--local-only` to either command. This example installs the latest release.

```bash
curl -fsSL https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/install.sh | bash -s -- latest --local-only
```

If detection fails, the installer also selects localhost. In localhost mode,
open [the admin wizard](http://127.0.0.1:8001/setup/).
From another computer, replace `user@server` with your SSH destination and run this
on that computer. Leave the session open while using the same localhost links.

```sh
ssh -N -L 8000:127.0.0.1:8000 -L 8001:127.0.0.1:8001 user@server
```

For a public deployment, route HTTPS through a reverse proxy on the host to
`127.0.0.1:8000`. Keep port 8001 behind a protected route or tunnel. Enter the
addresses you intend to use in the wizard. For a local trial use
`http://127.0.0.1:8000` and `http://127.0.0.1:8001` with the HTTPS proxy option off.

### Direct LAN access

For a trusted home network, you can bind both sites to the Docker host’s private
IPv4 address. In Proxmox, use the address assigned to the **Docker LXC**. Replace
`192.168.1.50` below with that address. If the installer already chose the right address,
skip to [first-time setup](#first-time-setup).

HTTP sends the setup code and login credentials unencrypted. Prefer the SSH tunnel
on shared networks. Restrict both ports to trusted devices and never forward the
admin port through your router.

If you already ran the localhost installer, keep the existing installation. From
the directory where you started the installer, run these commands on the Docker host.

```sh
cd storm-spotter-suite
cp -p .env .env.before-lan
```

In `.env`, update the two bindings and add or update the allowed hosts. Keep
`127.0.0.1` for the internal health checks.

```dotenv
PUBLIC_BIND=192.168.1.50
ADMIN_BIND=192.168.1.50
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,192.168.1.50
```

Apply the changes without removing volumes.

```sh
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml up -d --wait
```

Open `http://192.168.1.50:8001/setup/` in the other computer’s browser. For direct
HTTP, enter `http://192.168.1.50:8000` as the public URL and `http://192.168.1.50:8001`
as the admin URL. Leave the HTTPS proxy option off. To restore the original bindings,
copy `.env.before-lan` back to `.env` and repeat the Compose command.

## First-time setup

A new stack opens in **setup mode**. The public site answers "Storm Spotter Suite is being
set up" (HTTP 503), and every admin page leads to the wizard at `/setup/`.

![Setup wizard steps](diagrams/setup-flow.png)

### 1. Get the setup code

Run the remaining commands from the `storm-spotter-suite` directory on the Docker host.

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

[Back up the stack](operations-guide.md#backups) and review the
[release notes](../../CHANGELOG.md). To change channels, edit both image tags in
`.env`. Keep the project name and existing volumes. Then run these commands:

```sh
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml pull
docker compose -p storm-spotter-suite -f docker-compose.deploy.yml up -d --wait
```

Every app container applies any migrations its image has before it starts, so updating
containers one at a time (Dockhand, Watchtower) is safe too. See the
[Operations guide](operations-guide.md#upgrades).

## Next steps

- Take a first backup: the database plus the `keys` and `dbkeys` volumes
  ([Operations guide](operations-guide.md#backups)).
- Finish the Config pages you skipped ([Configuration guide](configuration-guide.md)).
- Give roles to your moderators and net control ([Admin guide](admin-guide.md#accounts-and-roles)).
