# Installation

Storm Spotter Suite ships as a Docker Compose stack. It runs anywhere Docker runs (Linux, Windows, macOS).

## Requirements

- Docker Engine with the Compose plugin (`docker compose`, v2.20+)
- A reverse proxy you already run (Caddy, Traefik, nginx, etc.) for TLS and public routing. The stack doesn't include one; it only publishes ports.
- No local Python is needed to run the app. For development without Docker, use Python 3.15 and [uv](https://docs.astral.sh/uv/), with GDAL installed for GeoDjango.

## What's in the stack

| Service | Purpose | Published port |
|---|---|---|
| `web` | Public map app (spotters, net control) | `PUBLIC_BIND:HOST_PORT`, default `0.0.0.0:8000` |
| `admin` | Admin control panel, a separate service (FR-111) | `ADMIN_BIND:ADMIN_HOST_PORT`, default **`127.0.0.1`**`:8001` |
| `worker` / `beat` | Celery background jobs and their scheduler (NWS polling, etc.) | none |
| `nwws` | NWWS-OI listener: warnings, storm reports, MDs and text products within seconds of issue (see *NWWS-OI* below). Idles until switched on in Config → Polling → NWWS-OI. | none |
| `keys` | One-shot, runs first: creates the stack's secret key, encryption key and Redis password in the private `keys` volume, and the database superuser's password in `dbkeys`, once (see *Generated keys and passwords* and *Database logins* below). | none |
| `migrate` | One-shot: sets up the app's own database login (see *Database logins* below), applies database migrations, then exits. `web`, `admin`, `worker` and `beat` wait for it. | none |
| `db` | PostgreSQL 19 + PostGIS 3.7, with the TIGER geocoder: the stack's own image (`docker/db`, `DB_IMAGE`) | none (internal only) |
| `redis` | Celery broker and cache, password-protected (generated) | none (internal only) |
| `aprs-api` / `aprs-listen` / `aprs-migrate` | Optional APRS monitor (`COMPOSE_PROFILES=aprs`): receive-only APRS-IS listener, its read-only API and its own database (see *APRS* below). Can run on a separate server instead. | none (internal only) |

`web`, `admin`, `worker`, `beat`, `nwws` and `migrate` all run from **one application image** and share the same database.

**Upgrading containers one at a time** (Dockhand, Watchtower, or `docker pull` and a restart) is safe: every app container checks at start for migrations its image has that the database doesn't, and applies them first. A Postgres lock lets one container do it while the others wait, and when nothing is pending the check only takes a second. The APRS monitor's containers do the same for its database. `AUTO_MIGRATE=false` in the env file turns this off and leaves migrations to the `migrate` service alone.

## Local Installation

```
git clone https://example.org/example/storm-spotter-suite.git
cd storm-spotter-suite
cp .env.example .env
# Edit .env: at minimum set DJANGO_SECRET_KEY and POSTGRES_PASSWORD.
docker compose up --build
```

`docker-compose.yml` is for local development: it builds the image from source and bind-mounts `src/`, so code changes reload without a rebuild. Deployed environments use `docker-compose.deploy.yml` instead (see CI/CD below). To run the latest dev image on another server by hand, see [local deployment guide](local deployment guide).

### First administrator account

On a new install, the **first-time setup** wizard creates it (next section). Or, before the first start:

- **Bootstrap from the env file (no shell needed):** set `DJANGO_SUPERUSER_USERNAME` and `DJANGO_SUPERUSER_PASSWORD` (optionally `DJANGO_SUPERUSER_EMAIL`) in `.env`, or in a deployed environment's `ENV_FILE`. On the next start or deploy, the `migrate` service creates that superuser, but **only if the database has no superuser yet**. After that the variables are ignored: no second account and no password changes. The password must pass the normal password rules, or the deploy fails with the reason. After your first login, change the password in the admin panel and remove `DJANGO_SUPERUSER_PASSWORD` from the env file.
- **Or interactively:** `docker compose exec admin entrypoint manage createsuperuser`

An install that already has a superuser, either way, skips the wizard.

### First-time setup

A new stack (`docker-compose.deploy.yml`) with no administrator yet opens in **setup mode**:
- The public site answers *"Storm Spotter Suite is being set up"* (HTTP 503) to everyone.
- Every page of the admin site leads to the setup wizard at `/setup/`.

To start, find the **setup code** in the `migrate` service's log, or in the `admin` service's log as it starts. It sits in a box headed `FIRST-TIME SETUP`:

```
docker compose -p <project> -f docker-compose.deploy.yml logs migrate admin | grep -A1 "FIRST-TIME SETUP"
```

How the code is protected:
- It's 25 characters long. Capitals, spaces and dashes don't matter when you type it.
- It's also saved in the `keys` volume as `setup-code`, readable only by the app. The database keeps only a keyed hash of it.
- After 10 wrong codes from one address in an hour, or 50 in all, the page refuses even the right code until the hour is up.
- A code not used within 24 hours is replaced at the next start.
- When setup is finished, the code stops working for good, and the next `migrate` deletes the file.

The wizard's steps are below; the list at the top of each page links to every step. Each is saved as you go, and everything it sets can be changed later in **Config → Site settings**.

1. **Site addresses:** the public and admin sites' addresses, and whether they're behind an HTTPS reverse proxy. The allowed host names, trusted origins and proxy settings are worked out from these. Also the site's time zone.
2. **First administrator:** your account. It's a superuser in the *administrator* group. You're signed in as it for the rest of the wizard.
3. **Database administrator** (optional): a PostgreSQL **superuser** login for whoever looks after the database. The app never uses it and doesn't keep its password: save the suggested one before you continue. The admin service makes it with the database's superuser (see *Database logins*). It also makes `sss_readonly`, a role that can read every table of the app, for reporting logins: `GRANT sss_readonly TO <login>`. Connect with the DBA login like this: `docker compose -p <project> -f docker-compose.deploy.yml exec db psql -U <login> -d spotter`.
4. **Email** (optional): the SMTP server for password resets and email checks, with a button to send a test message.
5. **NWS contact:** an email address or web page for the National Weather Service's User-Agent rule. Alerts aren't fetched until it's set.
6. **The rest of Config, in order:** people and accounts (privacy requests, profile photos, Slack notices of new accounts, public safety role by email domain); your NWS offices and the map's alert reach; weather data (polling, where SPC products come from, NWWS-OI, site-wide placefiles); Slack alerts (delivery, CWA and national streams, alert cards); sign-in (Slack works best at this time); distress calls and the API; storm reports (preloading ZIP code centers) and photo storage; organizations and nets; the map (event types, layers, base maps, observations, automatic radar, playback, radar colors, GR placefile streams, APRS, FCC ULS data, people positions); place lists. Each step explains the settings and shows the Config sections that set them, forms and all, on the wizard's page; some say what's set now. Saving goes through Config as usual and brings you back to the step. Skip any you don't need. Before the site opens, only the wizard's own session, signed in as the administrator from step 2, can use Config.
7. **Open the site:** the code is retired and the public site opens.

**Running it again:** a signed-in superuser can open **App Config → Setup wizard** (`/setup/` on the admin site) at any time to change these, or to add another administrator or DBA login. It asks them to show it's them again first: their password, or, for a Slack, Google or Microsoft sign-in, signing in with it again (a sign-in in the last 5 minutes counts). No code is needed then. The guide steps (6) need only a signed-in superuser.

**Stacks without the `keys` service** (an older compose file) still get the wizard. The code is only in the `migrate` log then.

### Generated keys and passwords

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

### Database logins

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

## Configuration

Configuration lives in two places:
- **The env file (`.env`)** holds what's needed before the database can be reached or the containers can start: ports and binds, process counts and the Postgres upgrade switches, and the database and Redis logins and keys if you don't use generated ones. See [.env.example](../.env.example). `.env` is git-ignored and must never be committed.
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
| `ADMIN_BIND` | Leave as `127.0.0.1` unless you deliberately expose the admin panel through a VPN or internal proxy |
| `NWS_USER_AGENT` | **Required for ingest.** api.weather.gov wants the app name and a contact for whoever runs the deployment, e.g. `storm-spotter-suite (ops@example.org)`. Until it's set, ingest is paused and the admin Status page says so |
| `FIELD_ENCRYPTION_KEY` | **Required to save Slack credentials and the SMTP password** (they're encrypted with it). Generated by the `keys` service if blank (deploy stacks). Otherwise generate one with `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep it stable: changing it makes stored Slack secrets unreadable, so you'd re-enter them |
| `DEV_SEED_CWA` | Dev only: an office code (e.g. `BMX`) to select as primary on deploy, if none is selected yet |
| `ADMIN_BASE_URL` | The admin panel's URL: shown as **Admin panel** in the user menu on the main site to people who can use it (administrators), linked from Slack notices of new account requests, and used to show the sign-in callback URLs to register (Config → Sign-in). Blank = no Admin panel link, and Config → Sign-in uses the URL you view that page at |
| `WEBAUTHN_RP_ID` | Optional. A parent domain shared by the public and admin hosts (e.g. `example.org`), so one passkey works on both. Blank = passkeys are per host. Changing it later invalidates existing passkeys |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `EMAIL_TIMEOUT`, `DEFAULT_FROM_EMAIL` | Outgoing mail for password reset and email verification. Without `EMAIL_HOST`, messages are only written to the log, and two-factor can be turned on without a verified email. `EMAIL_TIMEOUT` is how many seconds to wait on the mail server (default 30) |

## Sign-in

People can sign in with **Slack**, **Google**, **Microsoft**, an **email + password**, or a **passkey**, shown side by side on the sign-in page (Slack and Google first). Two-factor (authenticator app plus recovery codes) and passkeys are optional for everyone, from *Two-factor & passkeys* in the user menu. There are no emailed sign-in links.

Turn each option on in the admin panel: **Config → Sign-in**. Client secrets are encrypted with `FIELD_ENCRYPTION_KEY`. The page lists the exact callback URLs to register for both the public and admin hosts:

- **Slack:** reuse the relay's Slack app. Download a fresh manifest from Config → Slack Streams → Delivery Configuration (it adds the `openid email profile` user scopes and the callback URLs) and update the app with it, then copy *Client ID* and *Client Secret* from the app's Basic Information page. Sign in with Slack only accepts people from the relay bot's workspace plus any **trusted workspaces** you add on the Sign-in page. For other workspaces, turn on *Manage Distribution* in the Slack app.
- **Google:** Google Cloud → APIs & Services → Credentials → *OAuth client ID* (Web application), with the redirect URIs from the Sign-in page.
- **Microsoft:** Microsoft Entra → App registrations (Web platform), with the redirect URIs from the Sign-in page and a client secret. Set *Tenant* to `common` (any Microsoft account), `organizations` (work/school only) or your tenant ID.
- **Email + password:** on by default. If you turn it off, staff can still sign in with a password, so the admin panel can't lock you out.

New accounts give their name, an optional callsign, confirm they are 13 or older, and agree to the Privacy Policy, Disclaimer, Trademarks policy and Code of Conduct (from `docs/`, recorded with version, time and IP). The profile page also takes a GMRS callsign, a DMR ID and a public safety radio ID (all optional; shown with the person's storm reports to signed-in, approved users). Phone numbers and an emergency contact are added on the profile page and are required before submitting reports or using net control.

**Every account needs approval**, by an administrator or automatically for Slack members (below). Signing up (with email or Slack/Google/Microsoft) creates a *request* with the person's name, phone and email. Approve or reject it in **Config → Accounts** (the tab shows a count of waiting requests), or create the account yourself there with *Add a person*: they then sign in with Slack/Google/Microsoft using that email (matched only when the provider has verified it) or set a password with *Forgot password*. **Trained spotters:** administrators mark people who've completed spotter training (e.g. NWS SKYWARN) in **Config → Accounts → Trained spotters** (search by name, callsign or email), with the *Trained spotter* tick when approving a request, or with the Django admin's *Mark/Unmark … trained spotters* actions. The training dates on a person's profile are what they entered themselves; only an administrator's mark counts. Their reports then show 🎓 *trained spotter* on the site and in Slack, and the public view can filter to them. Each report keeps whether its sender was marked at the time. Optionally, Config → Accounts can post a short notice to a Slack channel for each new request (name and a link, never contact details), and sets who is approved automatically on signing in with Slack: members of any approved workspace (this site's own plus the trusted ones on Config → Sign-in; the default), this site's workspace only, or nobody. Someone already waiting is approved the next time they sign in with Slack from an approved workspace.

**Profile photos (FR-94, FR-180).** People's photos show in the top bar, the spotter directory and profile pages, and as their icon wherever their location is on a map: their own marker, their station on a net map, and an APRS station with their callsign (signed-in viewers only). Without one, their initials show (and maps keep the usual icon). Each person can upload a photo (Profile → *Profile photo*), and the photo from their Slack or Google sign-in is copied when they sign in with it (refreshed at each sign-in; Microsoft sign-in carries none). Every photo is cropped to a square, re-saved without its metadata, and kept in the `media` volume (`media/avatars`), so pages never load images from Slack or Google. **Config → Accounts → Profile photos** turns uploads on or off, picks which sign-in photos are used and in what order (default Slack, then Google), sets the largest upload (default 5 MB), and has *Fetch sign-in photos for everyone now* for people who haven't signed in since. Each person chooses which photo shows (automatic: their upload first), or none, and who sees it is the *Profile photo* line of *Who sees my profile* (default: other spotters). A suspended, banned or deactivated person's photo isn't shown to others; removing an account deletes its photos.

**Privacy contact and data downloads (FR-187, FR-188).** Set **Config → Accounts → Privacy requests** to the person or role, and the email address, that handles privacy requests for your site. It's shown at the top of the privacy policy page, on everyone's profile page and in their data download. Until it's set, those say the site hasn't named one yet. Each person can download a ZIP of their own data from Profile → *My data* → **Download my data**, once every 10 minutes. It covers their profile, sign-ins, places, location history, storm reports and photos, net check-ins, messages and settings. It leaves out secrets, which staff acted on their records, and staff notes about them; those go through the privacy contact.

**Editing someone's profile.** Administrators can edit anyone's profile from **✏️ Edit profile** on their profile page, or by clicking their name in Config → Accounts: name, callsigns and radio IDs, emergency contact, training dates, time zone, ZIP code, phone numbers, CWAs, *Who sees my profile*, and their photo (choose which shows, upload one, or remove an uploaded or copied one). The change is recorded as made by the administrator. Their email, password, linked sign-ins, two-factor, places and location tracking stay theirs to change.

The admin panel uses the same sign-in page and options, with its own session (signing in on the public site doesn't sign you in to the admin). Only administrators get in. Make someone an administrator from the admin panel's Users list (*Set role* action), where you can also suspend and reinstate accounts.

### Removing an account

Open the person in the admin panel's Users list and choose **Remove account…**. Only administrators can do this, and you type the username to confirm. Staff accounts must have their admin role taken away first.

- **Under 13 (COPPA):** the account and everything it submitted are deleted:
  - sign-in links, emails, phones and emergency contact;
  - passkeys and 2FA;
  - policy agreements and login history;
  - spotter reports and the bot's Slack posts of them.

  This follows COPPA: once you know you hold a child's personal information without parental consent, delete it.
- **Other reason:** you choose either:
  - **delete everything** (as above), or
  - **erase personal details**: sign-in is blocked and the account becomes `removed-<id>`, but its reports stay, with no name or callsign.

  A reason is required.

Slack posts sent by webhook, or that Slack refuses to delete, can't be removed automatically. The result message gives the count, and you delete those by hand in the spotter channel.

Every removal is logged under **Accounts → User removals**: who removed the account, when, why, and what was deleted. The log keeps nothing about the person, so don't put their details in the reason.

The generic Django delete for users is turned off; use Remove account instead.

## Spotter reports

Approved users with a complete profile (name, a phone, an emergency contact) send reports from **Send a report** on the home page, or from the *📝 Report what you see* link on each alert post in Slack (turn that link off per alerts stream on Config → Slack Streams → CWA Streams). The report page is built for phones:
- **Report source:** *Self* by default, or a 3rd party (via amateur radio — their callsign; a member of the public or a trained spotter — their name; phone optional), or something heard (EMA, radio, TV, social media with a link). Third parties' names and phones are kept for follow-up but never posted to Slack or shown publicly. The reporter's own callsign comes from their profile.
- **1. Location:** one method — *Use my location* or a pin on the map, *Cross streets*, or a *Landmark* (with city and state) — plus an optional comment. Typed places are looked up as soon as the place, city and state are filled in, and a pin shows on the form's map where it was found (FR-115): if it's wrong, the reporter drags the pin or taps the map, and their point is used instead (drawn as exact; a pin they didn't move is drawn as approximate). With no signal, or if nothing is found, the report still goes out with the place as typed and is looked up again after sending; one that can't be found still goes to Slack and the list, just not the map. Choose the lookup services in **Config → Reports** (*Off* turns the lookup off; a reporter can still tap the map). Each person can look up at most 30 places a minute; change it in **Config → Reports** (*Address look-ups per person per minute*, which also limits Places → Home & Work).
- **2. When:** the time it happened, in the reporter's time zone (set on their profile; the default is in Config → Reports), defaulting to now. Stored in UTC.
- **3. What happened:** one group — *Severe* (tornado, funnel or can't tell; rotating wall cloud; hail by the NWS size chart or measured; damaging wind by Beaufort scale or measured; flooding; damage with a description, including structural damage; injuries/fatalities), *Non-severe* (rain, snow, sleet, freezing rain, lightning, wind below severe, temperature, fog) or *Misc* (power outage, downed power lines, fire, safety concern, wreck, road blocked, other), each with notes. Injury and fatality counts are stored separately and are never posted to Slack, shown publicly or put on the map; administrators can see them in the admin panel.

Above **Send** the reporter acknowledges the report is accurate and complete to the best of their knowledge. Once the report reaches the server, the page goes back to the home page with a "Report sent" notice. If there's no signal it stays on the report page ("Not sent yet") and keeps retrying, then goes back once it's sent. **Cancel** returns to the home page without sending (it asks first if anything has been filled in).

In Slack, a report filed from an alert's link shows an **In response to** block: the warning, its **Warning ID** (the VTEC event, e.g. `KBMX.TO.W.0042`, also shown on the alert post itself), whether it's still in effect, and a note that this is the spotter's observation for that warning, not an NWS update. Any other active warnings whose area contains the reported location are listed under it, so reports filed without the link are still tied to the warning they fall in.

**Map icons by report type.** On the maps, in the legend, in the GR placefile of storm reports and on Slack's report maps, a spotter report is drawn with an icon for what was seen (🌪️ tornado, 🧊 hail, 🔥 fire, …) on a white disc ringed in its hazard colour. Set them in **Config → Reports ▾ → Report icons**: for each kind, any emoji or a small PNG (at most 256×256 px and 200 KB; it's shrunk to 48×48, so keep it simple, ideally with a transparent background), or back to the default. A report that says several things uses its most significant kind's icon (tornado before hail before wind), unless that exact combination has an icon of its own: add one under *Combinations* (e.g. Tornado + Hail). Maps pick up changes within a minute. Emoji in Slack maps and the placefile icon sheet are drawn with the Noto Color Emoji font, which the Docker image includes; an uploaded PNG needs no font.

If there's no signal, the report is kept on the phone and shown as *Not sent yet*; it's retried every 15 seconds and when the connection returns, and sent exactly once. The page itself also opens without signal once it has been visited.

Reports publish immediately to the **Unconfirmed spotter reports** stream (Config → Slack Streams → CWA Streams), marked *Spotter report — not an official NWS report*, with a map pin. When net control marks one **Relayed to NWS**, its Slack post is edited to say so (bot mode; with a webhook, a short "relayed" message is posted instead, since webhook posts can't be edited). A report net control **rejects** is hidden from the map and lists, and its Slack post is deleted, with its thread replies and photos (bot mode; webhook posts can't be deleted, so they stay). Undoing the rejection posts it again. Only administrators can delete a report permanently. *Not relayed* changes nothing in Slack. Nobody can delete their own report; only administrators can, in the data admin.

**Editing a report.** The sender can correct their report from **My reports** (or *Edit my report* in its popup), using the same form, filled in. Set how long in **Config → Reports** (30 minutes to 24 hours, default 2 hours after sending, or off). A report in a net also locks when net control secures that net, whichever comes first. Once net control has relayed, not relayed or rejected a report, it's locked by default; Config → Reports can allow edits instead, and the net queue then marks it **✏️ EDITED AFTER** so NCS can follow up. Every edit is kept (what changed, from what to what) and shown in the report popup. In an active net the log gets a line too. In Slack the post gets an *edited* mark and a threaded note of what changed (bot mode); with a webhook, a short "Correction to a spotter report" message is posted. Changes to a third party's contact details and to injuries / fatalities are never spelled out in Slack or the net log.

**Code of Conduct flags.** Any approved user can flag someone else's report (*🚩 Report a problem…* in its popup) as false or misleading, showing injured or deceased people, sharing personal or casualty details, illegal, harassment, or something else. People with the **moderator** role and administrators get a **Moderation** tab with a count of reports waiting. They **hide** a report or **dismiss** the flags. Hiding takes the report off the map and lists and, with bot delivery, **deletes its Slack post**, thread replies and photo uploads; **Unhide** posts it to Slack again as a new message. (Webhook posts can't be deleted, so with webhooks they stay. Net control's *Reject* is different: it replaces the post with the "removed" notice.) A moderator can unhide what moderation hid. Moderators don't need a flag: every report's popup (click it on the map, in the report lists or in net control's queue, then *Full report…* / *Details*) has a **Moderation** bar at the top (open when the report is flagged or hidden) to hide it with a reason and an optional note, unhide it, or dismiss flags, without leaving the page; the map and lists update straight away. Only administrators delete reports: Data admin, or **Delete permanently** in the same bar (its Slack messages are deleted too, in bot mode).

**Suspensions and bans (FR-109).** On a person's profile page (the sender's name on the Moderation tab links there), moderators and administrators get an **Account standing** section:
- **Moderators** suspend for 1, 6, 12, 24 or 48 hours, never longer. The account comes back on its own when the time is up (checked every minute). They can't suspend administrators or other moderators, and can't change or lift an administrator's suspension or ban.
- **Administrators** suspend or **ban / lock** anyone but themselves, moderators included, for a set time, until a date, or with no end. A new one replaces the current one.
- A reason is always required. **Every suspension or ban notifies the administrators**: a notice in the Slack channel set under Config → Accounts → *Tell administrators in Slack*, and an email to each administrator when the site sends email.
- A suspended person can't sign in (and is signed out). Current suspensions are listed on the Moderation tab and in **Config → Accounts → Suspended and banned**, with *Lift*. The data admin's *Suspend selected users* (no end) and *Lift suspension* actions do the same. Lifting doesn't undo a person's own deactivation, and reactivating doesn't undo an open suspension.

**Photos.** The report form's *4. Photos* section takes photos from the phone (or computer) and up to 5 links, or one of *Sent via Slack*, *Available on request — contact me* or *No photos*. Photos are shrunk on the phone before sending and wait on the phone with the report when there's no signal. The server turns each one upright, removes its metadata (location, camera, serial number) and makes a thumbnail. The photo's own time and GPS position are kept and shown in the popup to net control, public safety and moderators only. Approved, signed-in users see photos in the report popup, and they're posted with the report in Slack (Config → Photos); nobody else sees them, except through a share link. Moderators can hide a single photo from the popup. Only administrators delete photos (Data admin → the report), which also deletes the files.

**Config → Photos** (administrators):
- **Store uploaded photos on:** this server's disk (the `media` volume; the default) or S3-compatible storage (AWS S3, MinIO, Backblaze B2, Wasabi, …) with bucket, region, endpoint, folder, addressing style and keys. The secret key is stored encrypted, like the Slack token. Saving S3 settings writes, reads back and deletes a test file; **Check the storage now** does that again any time. Keep the bucket private. Each photo remembers where it was stored, so after switching, keep the old storage available for older photos.
- **Show S3 photos:** through this site (default; works with a bucket on a private network) or straight from S3 with a link that lasts 5 minutes. Either way the site checks who may see the photo first.
- **Shrink photos to:** 1600, 2048, 2560 (default) or 4096 px on the long side, or full size. **Also keep the file exactly as sent** (off by default): metadata included, so only net control, public safety and moderators can download it.
- **Largest photo accepted** (default 15 MB) and **photos per report** (default 5). If a reverse proxy sits in front of the site, allow request bodies at least that large (for nginx, `client_max_body_size`); an edit that adds several photos sends them in one request.
- **Photo links:** shown as links only (default; the server never opens them), or also copied: each image is fetched once in the background from public internet addresses only (private, loopback and link-local addresses are refused, including after redirects), up to the size limit, and processed like an upload.
- **Photos in Slack:** posted with the report (default), or only a count ("sign in to see them"). Uploaded photos only; links are always listed. With the **bot**, each photo is uploaded to Slack (needs the `files:write` scope the map images already use) and shown in the report's post; photos that arrive from the phone after the post redraw it; a photo a moderator hides, a sender removes, or on a rejected report is deleted from Slack. With a **webhook**, Slack shows each photo from an unlisted, signed link on this site that stops working when the photo is hidden or the report removed; photos arriving after the post come in one follow-up message. Hidden photos are never posted.
- **Share links work for:** 7, 30 (default) or 90 days, or until revoked.

**Share links.** Any approved user can press *🔗 Share link…* in a report's popup and copy a link that shows that one report, photos included, to someone who isn't signed in. The page leaves out contacts and injuries / fatalities and asks search engines not to index it. Each person gets one live link per report. The sender, moderators and administrators can **Revoke share links** from the popup. A link stops working when it expires, is revoked, or the report is hidden or rejected.

**Places tab.** Signed-in people have a **Places** tab in the top bar (next to Directory, owner request 2026-12-16) with everything about their own map places, each on its own page: *My place lists*, *Home & Work*, *Location tracking*, *My placefiles* and *Placefiles for GR2Analyst* (shown when this site's placefile links are on). These used to be sections of the profile.

**My places (Home / Work).** In Places → Home & Work, anyone signed in can put their Home and Work on a small map: look up an address (with the geocoders set in Config → Reports), use their current location, or tap the map, then drag the pin to fine-tune. They show on that person's own home-page and net control maps as **My places**, a layer they can turn on and off (remembered with their display settings, below). Only that person ever sees them: they aren't in the shared map data, reports, exports or Slack. Addresses looked up there aren't added to the site's place cache, and the places are deleted when the account is removed.

**Place lists** (FR-90, FR-91, FR-181, FR-182). Anyone signed in can make their own lists of places in **Places → My place lists** (`/places/`): each list has a name and a colour, and holds places, each a **point** (tap the map, find an address, or use the device's location; drag to move) or an **area** (tap its corners, then *Finish*), with a name, comments and an emoji or small icon. Icons are uploaded (PNG, JPG or GIF up to 256 KB, shown at 64 × 64 or smaller) or picked from the person's own uploads and the public ones. Each list is a layer of its own in the map's Layers panel under *Place lists*, and in *Drawing order*; a list can be downloaded as GeoJSON. Lists are **private** to their owner: not in the shared map data, reports, exports or Slack, and deleted (with the person's private icons) when the account is removed.

A person can **ask for a list to be made public**, with a note. Requests show in **Config → Map → Place lists** (the Map menu shows how many are waiting): *Look at it* shows the list read-only, then **Approve** (optionally *On by default*, and an order) or **Decline** with a note the person sees. Approved, the list belongs to the site: everyone can turn it on, administrators edit it with the same editor (*Edit places*), and can rename, recolour, hide, remove or **return it to its submitter**. The icons it uses become public. The same page has the **icon library** (public icons, and private uploads for removing anything inappropriate; icons in use can't be removed) and **Settings**: lists per person (default 20; 0 turns place lists off), places per list (500), corners per area (1,000), icons each person may upload (50), and a Slack channel told about new requests (the Slack bot posts who asked, the list's name and size, and a link: never the places).

**Profiles and the spotter directory (FR-96).** Every approved user has a profile page, seen only by people signed in with an approved account (never by the public). Names on report popups and the net roster link to it, and the **Directory** tab lists everyone who shows their profile, searchable by name, callsign or CWA. On **Profile → Who sees my profile**, each person chooses, per item, **Other spotters** or **Officials only**:
- GMRS callsign, DMR / public safety radio IDs, training dates and CWAs default to *Other spotters*; phone numbers, email and emergency contact default to *Officials only*. Name and amateur callsign are always shown, as on reports.
- *Show my profile to other spotters* off: spotters see only the name and callsign, and the person isn't in the directory.
- **Officials** are administrators, moderators and the Public safety / EMA / NWS role, always. The **Net control** role counts while any net is active, and between nets only for people who took part in a net they ran (checked in, or had a report in its queue). Someone who opened a net without the role counts only while they're its acting NCS, and loses it when someone takes over or the net is secured.
- The choices also apply to report popups (GMRS and radio IDs kept for officials aren't shown to others). Phone numbers on reports (the reporter's, and a third-party source's) go to administrators, public safety and moderators (who verify reports) always (FR-97), and to net control on the same timing as above: the Net control role while a net is active or for reports in or from people in nets they ran, an acting NCS only while acting. That applies to the report popup, the report log and its exports. Moderators also have the **Report log** (and its CSV / GeoJSON exports), without the injuries / fatalities.

**Deactivating an account (FR-119, FR-120).** Nobody can delete their own account; on Profile → *Deactivate my account…* they can deactivate it. They're signed out and can't sign in again until an administrator reactivates them in **Config → Accounts → Deactivated accounts**. Meanwhile their phone numbers, emails and emergency contact are kept but shown to administrators only (not moderators, net control or public safety); name and callsign stay on their past reports and net logs; they're left out of the directory. Accounts with administrator access can't deactivate themselves: take the role away first.

**Your location on the map (FR-85/86/87).** Each signed-in person has a **My status** menu in the top bar, left of their name, on the home and net pages (kept with their account):
- **Status:** Offline (not shown), In service (travelling: asks whether to start live tracking), Responding, On site, Mobile 📱 (these start live tracking), Home (the Home place, else the ZIP centre), Work (Work place, else Home, else ZIP). Home and Work are **static**: the saved place is the person's position (to net control too), never the device, whether live tracking is on or off, with no age colour or age-out. Starting live tracking keeps the status; with tracking on, arriving at the place is recorded once in the history. ULS (the FCC license address) is listed but waits for the license data.
- **Live tracking** follows the device and records a position **at most once a minute**. *Start / Stop live tracking* in the box works any time; in Places → Location tracking, *When I sign in* chooses Start, Don't track, or Ask me. The browser's permission prompt is the consent. If the device's location is refused or unavailable, the map uses Home, else the **ZIP code** on the profile.
- **The live dot** is coloured by age: green under 5 minutes, yellow under 15, red under 1 hour, gray after that, until the person's **age-out** (15 minutes to 24 hours, default 1 hour), then it isn't shown. Stopping tracking leaves the last position showing until it ages out.
- **History:** every recorded position is kept as the person's location history (their trail), for the person's choice of 5 days up to the site's limit, then deleted nightly. Stopping tracking doesn't delete it; *Delete my location history* on the profile does. Removing an account deletes it.
- **Config → Map → Location tracking** (administrators): record positions *whenever live tracking is on* (default) or *only while checked in to an active net*, and the history limit (default and maximum, 30 days by default).
- **Who sees what:** net control sees a checked-in person's status and live dot on the roster and net map, and a *trail* link that shows or hides that person's trail (while checked in) on the net map, each in its own colour; Ctrl/⌘-click opens the history page instead. In their own status menu, *Show my trail* draws the person's last 24 hours on the map they're on. Trails (*Location history* on a profile, or from the net page) are visible to the person, administrators, the Public safety role, net control for the time the person was checked in to their net, and other spotters if the person shares *Location history* with spotters under *Who sees my profile*. Home, Work and the ZIP are never shown to others, except as the position net control sees while the person's status is Home or Work.
- **Departing / arrived (nets):** someone checked in to the active net sees a *Net* section in their status menu: *Departing for* Home, Work or a place they type, *Depart with status* (In service, Responding, Mobile or On site), an optional ETA and live tracking on the way, then *Tell net control*. The net log gets a *Departing* line, the roster shows "→ On the way to …" with the ETA (red once overdue), and their status becomes the one picked (shown in the log line). *Arrived* logs the arrival and sets Home, Work or On site; net control can also press *Arrived* on the roster when it's reported on the air.
- **ZIP centres** come from the US Census Bureau's ZIP (ZCTA) list: load it once in **Config → Reports → ZIP code centres** (a 1 MB download, run in the background) or with `manage.py load_zip_centroids` (`ZIP_CENTROIDS_URL` points at the file). A ZIP not in the list is looked up with the geocoders.
- **Distances** in nautical miles with a compass direction ("12.4 nm NE", or "you're inside" an alert) appear in map popups, the Active alerts and Recent reports lists (*Nearest first* sorts the reports), and on the net page's report queue and station roster.

## Times and time zones

Times are stored in UTC but always **shown in local time**, marked with the zone (`14:05 CDT`): the zone on the person's profile, or else the site's **Default time zone** (Config → Reports), which signed-out visitors see too. That covers the top-bar clock (hover it for UTC), the map, report lists and popups, net pages and logs, and the admin console. Slack posts, which have no single viewer, show the site's default zone: `19:34 CST Dec 02` (UTC only if no default zone is set), plus the reporter's own zone on a spotter report when it's a different one.

## Live map

The home page shows a live map between the **Active alerts** and **Recent reports** panels. It draws:

- active alerts in the NWS colours and styles used on the Slack maps (Config → Map → Event types);
- storm reports coloured by hazard: spotter reports as dots (🎓 for trained spotters; ✓ when net control relayed it to NWS; rejected ones aren't shown) and NWS Local Storm Reports as diamonds (official, never marked unconfirmed);
- the selected CWA outlines;
- repeaters that have a location (Data admin → Repeaters), as small **R** markers; the popup says when each was **last used**;
- optional radar, off by default (see below).

The **Recent reports** panel lists the same reports. Its **Filter** sets which reports both the list and the map show: the time window (1–48 h, default 24), spotter reports and/or NWS LSRs, hazards (LSR types that aren't one of the spotter hazards, like snow or heavy rain, are under *Other (NWS)*), trained spotters only, and whether to include test reports.

**Legend:** lists the alert types, spotter-report hazards and LSR types in the part of the map you're looking at (it updates as you pan and zoom), plus the SPC outlook's categories when that layer is on. Click a type to hide it (it's struck through), click again to show it; **Show all** brings everything back. Hidden types are remembered along with the other map choices (see *Display settings* below), on the home page and the net control map separately. Clicking a hidden item in the Active alerts or Recent reports panel shows its type again.

**Arranging the panels** (home page and net control): drag the border between two panels to resize them (or focus the border and use the arrow keys). **–** in a panel's corner minimizes it: a side panel becomes a thin labelled strip, a bottom one a title bar, and the map takes the space; click the strip (or **+**) to bring it back. **⤢** on the map fills the page with it (again, or Esc, to go back); **⟲** resets the layout. **Auto-hide** (⇤ on the left sidebar, ⇥ on the right, ⤓ on the bottom bar) hides that whole sidebar or bar and gives its room to the map; a slim tab with its name stays at that edge. Point at the tab (or tap it) and it slides out over the map; it slides away when you move off it, click elsewhere or press Esc. **📌** turns auto-hide off. Not on phones, where the panels are stacked. Each page's layout is remembered (see *Display settings* below). On phones, where the panels are stacked, minimize folds a panel to its title. Minimized panels keep updating in the background. The map's **Layers** tool (layers, radar, base map, drawing order, refresh) is its own panel at the top of the right-hand column, so it never covers the map's radar caption or legend; it starts minimized to a title bar, and click it to open. A scale in statute and nautical miles sits at the map's lower right.

**Display settings** (FR-84): map layers and style, radar choice, hidden legend types, the Recent reports filter and panel layouts are saved with the person's account, so they follow them to another phone or computer. A copy is also kept in each browser so pages draw at once. On their profile, under *Display settings*, a person can switch to keeping them on each device only, or **Reset to defaults**, which clears them on every device the next time each one loads a page. Nothing to configure.

**SPC outlook:** tick *SPC outlook* in the Layers box and pick a view: Day 1, 2 or 3 categorical; Day 1 and 2 tornado, wind and hail probabilities (Conditional Intensity Group areas are drawn as dashed outlines); Day 4 to 8; or fire weather Day 1 and 2. Colours are SPC's own, and the latest issuance is shown as soon as SPC publishes it. *SPC mesoscale discussions* adds the MDs in effect, with a link to each. Both are fetched only while ticked. The Layers box scrolls when it's taller than the map.

**Alerts beyond your CWAs** (Config → CWAs, *Alerts on the live map*): the map can also show alerts from outside your selected CWAs, for context:
- *Selected CWAs only* (default): as before.
- *Everything in your CWAs' states*: no extra download (the NWS query is already by state).
- *Nationwide*: one bigger request every poll (1 to 20 MB on busy days).

Only your selected CWAs' alerts are posted to Slack, listed on Status or kept in history; the others are drawn on the map only (their popup says so), and each browser gets just the part of the country in view. Zone-based alerts (watches, advisories) need zone shapes, fetched about 60 per poll, so after switching to *Nationwide* the full picture takes roughly 15 minutes the first time; shapes are kept after that.

**Layers:** the map's **☰ Layers** button (top right) holds the layer, radar and display choices. It starts collapsed and glows briefly when the page loads so it's easy to find; open, its list scrolls inside the map.

**Layer filters** (FR-12): some layers have filters under their checkbox while they're on. All are saved with the person's display settings.
- **Alerts:** *Warnings*, *Watches*, *Advisories* and *Statements & other*. They come from the alert's VTEC significance, else its event type, else the end of its name. They also apply to the legend and to playback. The Active alerts panel still lists everything.
- **APRS stations:** *Heard within* (15 min, 30 min, 1 hour or 2 hours, or everything the server sends) and *Heard on RF only*, which hides stations heard only over the internet. Stations sending a Mic-E emergency or priority always show.
- **Storm reports:** filtered on *Recent reports*, as before.

**Placefiles** (FR-149): GR-style placefiles, the `.txt` files GR2Analyst, GRLevel3 and other GRLevelX programs read (spec: grlevelx.com/manuals/gis/files_places.htm), show in the Layers tool under *Placefiles*, each with its own on/off.
- **Site-wide (Config → Polling → Placefiles):** add a **live URL** (the server fetches it and its icon/image files, then again at the file's `Refresh`/`RefreshSeconds` or the interval you set, **but only while someone has it switched on** or it's on Slack maps: with nobody looking it's idle and not polled, and the first person to turn it on gets the last copy at once and a fresh one a few seconds later; the check runs as the *placefiles* feed on Config → Polling, every 30 s by default) or **upload a file** (static: landmarks, outlines) with its icon/image files. Per placefile: *Offer in Layers*, *On by default*, *On Slack maps* (drawn on Slack alert map images: lines, shapes, icons, text; not image textures), and for URLs *Send lat/lon* (GR-style `?version=1.2&lat=…&lon=…`, the primary CWA's centre). The page shows each one's item count, skipped lines, last fetch and any error; a failed fetch keeps the last good copy.
- **Private networks:** by default the server only fetches placefile URLs (and their icons) from public internet addresses on the standard web ports, so a URL can't be used to reach the server's own network. To use, say, a GRLevelX placefile server on your LAN, tick *Allow live URLs on private networks* in Config → Polling → Placefiles.
- **Each user (Places → My placefiles):** upload placefiles from their own computer, with the icon/image files they use (matched by file name). Only they see them. Nothing in a user's placefile is fetched from the internet: icons it references by URL simply aren't drawn, and the page lists them. The per-user limit (default 10, or 0 to turn this off) is in Config → Polling → Placefiles.
- **What's drawn:** `Line`, `Polygon`, `Triangles`, `Image` (as an overlay on the textured points' bounds: right for georeferenced rectangles), `IconFile`/`Icon` (rotated, hover text), `Font`/`Text`, `Object` (pixel offsets), the old `Place:`, `Color`, `Threshold` (an item shows only while the map's visible height is within its threshold in nautical miles) and `TimeRange` (items whose range holds now, plus the newest frame that has started even after its range closed: a loop such as CIMSS ProbSevere runs a few minutes behind real time; the map is sent only that frame, not the whole loop), plus `Title`. Lines that can't be understood are skipped and counted, as GR programs do. Limits: the largest placefile is a Config → Polling → Placefiles setting (2–50 MB, default 10 MB), 50,000 items, 1 MB per icon/image file.
- **This site's data for GR2Analyst** (FR-79): each topic is its own placefile, so people add only what they want: **storm reports** (spotter reports and NWS LSRs from the last 3 hours, without test reports; add `?hours=12` to a link for another window), **repeaters**, **net stations** (checked in to open nets, where the net map shows them), **net notes and traffic** (pinned in open nets), **organizations** (each one's area, labelled, with its organization-level roles), **coordination districts** (outlines and names, the district's coordinators) and **district counties** (each county's outline and name with its county coordinators, or the district's when it has none: best zoomed in); names only, no contact details, and each also one organization per link (`?org=`) and **my place lists** (the person's own place lists and the public ones, or one list per link: points as their uploaded icon or a dot in the list's colour, since GR programs can't draw emoji; areas as filled outlines; the icon sheet is at the person's private link too, since their icons can be private). Each approved user makes their own private links on **Places → Placefiles for GR2Analyst** and pastes them into GR2Analyst (*Windows → Placefile Manager → +*). A link shows what its owner may see; **Make new links** replaces them (the old ones stop working), and they stop working if the account is suspended, deactivated or removed. On **Config → GR Placefile Streams** (its own tab), choose which topics are offered, who may use them (private links only, the default, or also plain links for storm reports and repeaters, which the public map shows anyway; net stations and notes always need a private link since they show where people are), the report window and how often GR refetches. Icons and labels are generated; links use the address the program asked for, so give out links from the public site's address.

**Distress calls** (FR-163 to FR-166). Signed-in, approved people can raise a distress call from **🆘** in the top bar: **PAN-PAN** (urgent: they need help, no immediate danger to life) or **MAYDAY** (grave and imminent danger to life), with an optional reason. The dialog tells them to call 911 first if life is at risk: this isn't a life-safety system. While it's open:
- they're on the home and net maps with a pulsing SOS (red) or PAN (amber) marker above every other layer, at their live position (recorded whatever the site's record mode, so it follows them), else their Home place or ZIP centre;
- it's posted to Slack, with their updates, moves, an upgrade to MAYDAY and the closing in the message's thread;
- the top bar shows it, with *Send an update*, *Upgrade to MAYDAY* and *Close my distress call* (a reason is required).

**Config → People → Distress calls** (the People menu counts open ones): open calls (an administrator can close one for the person, with a reason, e.g. after reaching them by phone), the record of past calls, and settings: on or off, who sees others' calls (everyone signed in and approved, the default, or only net control, public safety and administrators), the Slack channel for the bot (threaded) or a webhook (each message on its own), and how often moves are posted (default at most every 5 minutes, after 500 m).

**Playback** (FR-98 to FR-100). Signed-in people can replay the map over a past window: **▶ Playback** in the map's header opens a bar along the bottom of the map. Choose the last 1, 3, 6, 12 or 24 hours (or a custom start and end), **Load**, then play, pause, step or drag the slider (times in local time), at 1, 2 or 4 frames a second, looping or not. Radar, alerts and storm reports show as they were at each frame; the other layers stay live, and the live refresh leaves radar, alerts and reports alone until **Back to live**.
- **Alerts** are what was actually in effect at that moment, from the alert history: each message from when it was sent until the next one or its expiry; a cancellation or expiry ends it. Alerts beyond your CWAs (the map's wider reach) are a live snapshot only, so they aren't in playback.
- **Storm reports** (spotter reports and NWS LSRs, filtered like Recent reports) stay on screen for at least 5 seconds of playback after their time, or build up with *Keep earlier reports*.
- **Radar** follows the Layers panel's product and site: the national mosaic from the Iowa Environmental Mesonet's archive (frames every 5 minutes, years back); a single radar from IEM's archive of its scans (reflectivity and velocities), else from NOAA's Level II archive on AWS, which this site decodes itself (slower, one volume per 10 minutes at most; also correlation coefficient and ZDR). NOAA's GeoServer keeps no history, so it isn't used.
- **Config → Map → Playback**: the longest window (6, 12, 24 or 48 hours; default 24), how far back (7, 30 or 90 days, or no limit; default 30), where past radar comes from (IEM then Level II, the default; either alone; or no radar), and the mosaic's frame step (5 or 10 minutes).

**Drawing order** (FR-150): which layer draws on top of which. **Config → Map → Map layers** sets the site default (top of the list = on top): radar, SPC outlook and mesoscale discussions, CWAs, alerts, storm reports, repeaters, My places, place lists, the net map's reports and stations, and placefiles. Each site-wide placefile can be placed on its own; *Placefiles (any not placed on their own…)* holds the rest, including users' own. Each person can reorder their own map in the Layers tool under **Drawing order** (▲▼), kept with their display settings, and **Reset to site order** to go back. A layer someone hasn't placed themselves (a new placefile, say) goes where the site order puts it.

**Outlooks (HWO and flood discussions):** the home page's left pane lists, under Active alerts, each selected office's **Hazardous Weather Outlook**: the risks in the next three days from weather.gov's **Graphical HWO** ("Sun: Lightning 1 · Mon: Extreme Cold 1"), plus the spotter statement from a text HWO where the office still issues one (many, BMX among them, now publish only the graphical one). **Read…** opens the 7-day risk table (click a square for that day's county risk map from weather.gov), what the levels mean, and the text HWO. Any **Area Hydrologic Discussion** from the NWS National Water Center that names the office shows for 12 hours. The map's **Outlooks** layer puts an HWO badge inside each office's area, coloured by the highest risk in the next three days, and an AHD badge beside it. All of this is fetched with the text products (Config → Polling, every 15 minutes by default) whether or not HWO is ticked for Slack; Status shows a `ghwo:<office>` feed per office (an office with no graphical outlook says so). The server needs outbound access to `www.weather.gov` (`NWS_WEB_BASE`), and viewers' browsers load the risk maps from it. AHDs are national and experimental, and have no area shape in the API, so they're tied to offices by the offices they name.

**Surface observations and river gauges:** the map's **Surface observations** layer (off by default) plots each ASOS/AWOS station inside your selected CWAs (temperature over dew point, a wind arrow with knots and gusts; click for visibility, weather, sky and the METAR), and **River gauges** (on by default) shows every river gauge there, coloured by flood category, larger when at or above action stage; click one for its forecast, flood stages and hydrograph. In **Config → Map → Surface observations and river gauges**, choose where observations come from: the Iowa Environmental Mesonet (one request per state, the default) or api.weather.gov (one request per station), and the fallback used when that fails. **Config → Polling** sets how often each is fetched (10 and 15 minutes by default), but only while someone has that layer on: with nobody using it, the poll is skipped (Status shows "Idle: no one has the layer on"), and the first person to turn it on starts a fetch straight away. The server needs outbound access to `mesonet.agron.iastate.edu` (`IEM_API_BASE`) and `api.water.noaa.gov` (`NWPS_API_BASE`); viewers' browsers load hydrographs from `water.noaa.gov` (`NWPS_WEB_BASE`).

**NOAA Weather Radio coverage:** the map's **NOAA Weather Radio coverage** layer (off by default) colours each county in your selected CWAs by its NWR coverage (covered, partly covered, transmitter degraded or out of service, none listed) and marks the transmitter sites. Click a county for its SAME code and the frequencies that serve it; click a site for its frequency, power, status and the counties it broadcasts for. The data is NWS's county coverage listing from `www.weather.gov` (`NWS_WEB_BASE`, already needed for the graphical HWO), checked daily by default (Config → Polling → *NOAA Weather Radio*, up to a week) and downloaded only when it has changed, and like observations and gauges only while someone has the layer on.

**Base map:** *Roads*, *Satellite* or *Topographic* in the map's Layers box (each viewer's choice is kept). Roads is `MAP_TILE_URL`. In **Config → Map → Base maps**, pick a preferred source and a fallback for Satellite and for Topographic, or turn either off:
- **USGS The National Map** imagery and topo (the defaults): public domain, United States only, detail to zoom 16 (enlarged past that).
- **Esri World Imagery** (the default satellite fallback): worldwide; free use is under Esri's terms, with their credit shown.
- **OpenTopoMap** (the default topo fallback): worldwide, CC-BY-SA, a volunteer server meant for light use.
- **Custom:** any https tile URL with `{z}`, `{x}` and `{y}`, and its credit line. Check the provider's terms.

The map switches to the fallback when the preferred source's first tiles all fail to load.

**Hybrids:** *Satellite with roads* and *Topographic with roads* are the same sources (and fallbacks) with Esri's road and place-name tiles (`server.arcgisonline.com`, credited on the map) drawn over them, above the base map and under every data layer. Each is offered unless its box (*Also offer … with roads*) is unticked in Config → Map → Base maps; turning Satellite or Topographic off removes its hybrid too.

**Maidenhead grid squares:** a layer in the Layers box (off by default, each viewer's choice is kept), drawn in the browser with nothing fetched. The zoom picks the size: fields (`EM`) when zoomed out, squares (`EM63`) from zoom 6, subsquares (`EM63om`) from 11 and extended squares (`EM63om44`) from 15, each labeled, with the next size up drawn bolder. Its place in *Drawing order* is set like any other layer's.

**Map style:** *Dark* or *Light* in the map's Layers box. Dark mode uses `MAP_TILE_URL_DARK` if you set one (with `MAP_TILE_ATTRIBUTION_DARK`), and otherwise darkens the normal `MAP_TILE_URL` tiles in the browser, so it works with no extra tile service.

**Radar:** tick *Radar* and choose a product, a **Source** and the **Opacity** (10–100 %):
- *Reflectivity (national mosaic)*: all sites;
- *Reflectivity (single site)*, *Base velocity*, *Correlation coefficient* and *Differential reflectivity (ZDR)*: one radar, lowest tilt;
- *Storm-relative velocity*: one radar (a Level III product only).

**Which radar** (FR-189): one-radar products pick the radar automatically, per person, each time the radar refreshes: the radar nearest their live location (live tracking on) or APRS position if it's recent, else their Home place (or ZIP code), else the middle of their primary CWA, else the middle of this site's primary CWA; a radar with nothing current is passed over for the next. The caption says which (*Automatic: nearest your APRS position*). **Home radar** in the profile overrides that for the person; **Pick on map** fixes a radar until **Automatic** is clicked. **Config → Map → Automatic radar** sets how recent a position must be (2, 3 or 4 hours; default 3).

In clear air, CC is mostly noise (insects, ground clutter); it matters inside storms, where a drop in a hook or velocity couplet can mean lofted debris.

**Radar colours** (FR-89): for single-site products this site draws itself, **Colours** in the radar controls picks the colour table. That covers Level II reflectivity, velocity, CC and ZDR, and the Level III CC and ZDR images. The choice is per product and is saved with the person's display settings.
- **Built in:** reflectivity uses the NWS table from radar.weather.gov. Velocity, CC and ZDR use this site's own *Classic* tables, because no freely licensed NWS table for them was found.
- **Config → Map → Radar colours** sets the default for everyone per product and adds palettes in **GR2Analyst `.pal` format**, uploaded or pasted (20 KB at most). The file's `Product:` line (BR, BV, SRV, CC or ZDR) says which product it's for; if it has none, choose one. Velocity palettes in `KTS` or `MPH` are converted from the radar's m/s unless the file gives its own `Scale:`. The parts used are `Color`, `Color4`, `SolidColor`, `SolidColor4`, `Scale`, `Offset` and `Units`. Values under the first entry are left clear.
- **Removing a palette** moves anyone using it back to the site default.
- **Sources that send their own colours:** the national mosaic and tiles from IEM or the NOAA GeoServer come already coloured, so the map's source line adds "its own colours" for them.

**Where the radar comes from:** *Best available* (the default) prefers **Level II**, the radar's full-resolution data, and falls back to **Level III**:
1. **Level II, NOAA real-time** (`LEVEL2_CHUNKS_BASE`): the server reads NOAA's real-time Level II feed on AWS, which has a volume's lowest tilt about a minute after the scan starts, decodes the tilt and serves it to the map as its own tiles, with a colour bar. If the real-time feed has nothing current, it uses the newest complete volume file (`LEVEL2_ARCHIVE_BASE`). A decoded tilt is cached for an hour, so each radar is fetched once per scan however many people are watching.
2. **Level III, Iowa Environmental Mesonet** (`RADAR_TILE_BASE`, `RADAR_INFO_BASE`): the first choice for the mosaic and storm-relative velocity.
3. **Level III, NOAA / NWS** (`RADAR_NOAA_WMS_BASE`, the NWS GeoServer): the MRMS mosaic and each radar's reflectivity and base velocity. It has no storm-relative velocity, so that product shows base velocity, and the caption says so. CC and ZDR come from the site's latest Level III file in NOAA's archive (`LEVEL3_ARCHIVE_BASE`), drawn as one image.

A source is used only while its newest scan is under **7 minutes** old; otherwise the next one is tried. If none has a scan that recent (in clear air a radar may scan only every 10 minutes or so), the map shows the newest scan it can find, up to 30 minutes old, and the caption adds *… 12 min old, no newer scan from any source*. The caption's bottom line counts down to the **next scan** from that source: the radar's scan mode (its VCP, e.g. *VCP 212 · severe weather*, read from the Level II feed) and its recent volume interval give when the next volume starts, plus the source's usual delay (about 75 s for Level II, 2½ min for IEM, 2 min for NOAA; the mosaics follow their own 5- and 2-minute cycles). The map fetches the radar again then, rechecking every 20 s while it's late. The scan's age turns red past 5 minutes. Choosing a source puts it first; if it has nothing current, the map uses the next one and the caption says *… has nothing current*. The caption always names the level and source, e.g. *KBMX reflectivity 0.5° 18:33 CST · Level II*. The NEXRAD site list comes from IEM, with a built-in copy for when IEM is down.

Single-site products start on the radar nearest the map's centre. To change it, press **Pick on map** and click any NEXRAD site (Esc cancels). Picking a site while on the mosaic switches to that site's reflectivity. The caption in the corner shows the radar, product and scan time; scans older than 2 hours (a site that's down) aren't shown.

The map's status line shows when it was last updated and counts down to the next refresh (alerts, reports and radar update together); with radar on, the radar caption shows the same countdown. The **Active alerts** and **Recent reports** panels (every 60 s) and the home page's net log (every 30 s) show their own ↻ countdowns.

Clicking an alert or report in a side panel zooms to it. Each alert in **Active alerts** is tagged with the feed that brought it (*NWS API* or *NWWS-OI*; hover for how long after issue) and has **Full text…** (also in the alert's map pop-up): headline, description, instructions, the original NWWS-OI product text when there is one, and every message for the alert with its feed and arrival time. NWS Local Storm Reports link to their point in Google Maps (new window) from the map pop-up (clicking one in Recent reports opens it), the LSR detail and the LSR posts in Slack. Each viewer's filter, layer choices, map style, radar product, site, source and opacity, and refresh interval (30 s to 5 min) are remembered in their browser.

The visitor's browser loads the base map from `MAP_TILE_URL` (credit text in `MAP_TILE_ATTRIBUTION`; `MAP_TILE_URL_DARK` if set), Level III radar tiles from IEM (`RADAR_TILE_BASE`) and the NWS GeoServer (`RADAR_NOAA_WMS_BASE`); Level II tiles and CC/ZDR images come from this site. Satellite and topographic tiles come from the hosts chosen in Config → Map → Base maps (by default `basemap.nationalmap.gov`, `server.arcgisonline.com` and `tile.opentopomap.org`). The hybrids add Esri's road and place-name tiles (`server.arcgisonline.com`). The map images on Slack alert posts use the style chosen there under *Slack alert maps* (Roads light or dark, Topographic with roads, Satellite with roads); the server then fetches those tiles itself, plus Esri's road and place-name tiles (`server.arcgisonline.com`) for the hybrids. It keeps those base map and road tiles in Redis for a week, since each update to an alert draws the same area again; radar tiles are always fetched fresh. If you put a Content Security Policy in front of the site, allow images from those hosts. The server needs outbound access to IEM, the NWS GeoServer and NOAA's AWS buckets (`LEVEL2_CHUNKS_BASE`, `LEVEL2_ARCHIVE_BASE`, `LEVEL3_ARCHIVE_BASE`).

## APRS

APRS station positions (FR-9, FR-167 to FR-173) come from APRS-IS through an **APRS monitor**: a separate service, from the same image, with **its own database**. The app never stores raw APRS data; it asks the monitor for the stations in view.

**Receive-only.** The monitor logs in to APRS-IS with the read-only passcode (`-1`) and only ever sends its login line and `#filter` updates (server commands). It never transmits, acknowledges or replies to anything. APRS is public and unauthenticated (anyone can send packets as any callsign over the internet), so the map labels stations "via APRS" and marks positions only heard over the internet.

### Running the monitor

Two ways; the app talks to it over HTTP with a site key either way.

**In the stack** (simplest). Add one line to the env file and deploy:

```
COMPOSE_PROFILES=aprs
```

That's all: `aprs-migrate` creates a database named `aprs` (`APRS_DB_NAME`) on the stack's Postgres server, with PostGIS, and its tables; `aprs-listen` and `aprs-api` start. The app finds the monitor at `http://aprs-api:8000`, and both sides work out the same site key from `DJANGO_SECRET_KEY` (a one-way hash of it, registered as site `this-stack` on every deploy, so changing the secret key just works). Nothing to copy between them.

**On a separate server**, for when APRS data should live on a bigger machine: copy `docker-compose.aprs.yml` there, put an `.env` beside it with `APP_IMAGE` (the app's image) and `APRS_DB_PASSWORD`, then `docker compose -p aprs-monitor -f docker-compose.aprs.yml up -d --wait`. It runs its own PostGIS (tuned for disposable, write-heavy data) and publishes the API on `APRS_BIND:APRS_PORT` (default `127.0.0.1:8090`); put your reverse proxy with HTTPS in front. Create a key there with `docker compose -p aprs-monitor -f docker-compose.aprs.yml exec aprs-api python manage.py aprs_add_site <site name>` (it prints `APRS_MONITOR_KEY=aprs_…` once) and set the app's `APRS_MONITOR_URL=https://<your monitor>` and `APRS_MONITOR_KEY`; these always win over the in-stack defaults.

**Several sites, one monitor.** Run `aprs_add_site` once per site (e.g. dev and prod); each sends its own area and settings and only ever gets stations inside its own area. `aprs_sites` lists them, `aprs_add_site <name> --rotate` replaces a key, `aprs_remove_site <name>` removes one.

**The monitor owner's limits** (in the monitor's env, no site can go past them): `APRS_MAX_RETENTION_HOURS` (default and most 72), `APRS_SIZE_CAP_GB` (default 5), `APRS_MAX_AREA_KM2` (default 3,000,000), `APRS_IS_SERVER` (default `rotate.aprs2.net:14580`), `APRS_IS_CALLSIGN` (**required**: your callsign, the login name; any real callsign works for a read-only login. APRS-IS servers refuse `N0CALL`, so until it's set the listener waits and Config → APRS says so; change it, then recreate only `aprs-listen`).

### Setting it up

**Config → Map → APRS** (admin site):

1. Tick **Use APRS**, leaving **Measure only** on, and save. The monitor notices within seconds: while no site has sent it an area it checks every 10 seconds (*Check for new settings while idle*, 5 to 300 seconds; with several sites the shortest wins, and `APRS_IDLE_SECONDS` in the monitor's env is used until any site sets it). The app sends the monitor your area (the selected CWAs plus the margin, default 150 km) and the monitor starts listening. This also happens every 5 minutes (Config → Polling → *APRS monitor sync*), so a restarted monitor catches up; the **Monitor** section says whether it's *In sync*.
2. After a while (an hour is plenty), **What's in the feed** shows packets per hour by kind of station and packet type, how many history rows full history would write, and an estimate of the space 72 hours would take.
3. Choose what to keep for each kind (full history, last position only, or nothing), the history mode and how long to keep it, then turn **Measure only** off. While it's on, the map's APRS stations layer stays empty and says why under it in Layers.
4. Under **Map**, choose **Who shows** (everyone; everyone except weather stations, digipeaters and gateways, the default; registered users; or net participants) and whether the **APRS stations** layer is on by default. With *registered users* or *net participants* the layer is shown only to people who are signed in, since it would otherwise tell anyone which callsigns belong to this site.

The map then shows stations by kind (🚗 moving, 🏠 fixed, 📡 iGate, 📶 digipeater, 🌡 weather, 🔷 object, and more by symbol), with the callsign beside them when zoomed in. A Mic-E **emergency** pulses red (priority: amber). Each popup gives the symbol, Mic-E status, frequency, tone and offset, comment, when and how it was heard (on RF via which iGate, or internet only), the radio or software, an aprs.fi link and **Trail**.

**APRS as live location (FR-174).** While APRS is on, each person can tick *Use my APRS position as my live location* in Places → Location tracking, for their own callsign: any SSID, or the ones they list (e.g. `9, 7`). The app sends the list of followed callsigns to the monitor with its settings (at once when someone changes theirs), and the monitor always keeps those stations' last positions inside your area, whatever the store choices and even with Measure only on; outside the area they aren't heard, so tracking by APRS stops there. Every 20 seconds (Config → Polling → *APRS live locations*, at least 15) the worker asks the monitor for them and records each person's newest position into their live dot and location history, signed in or not, with the usual record mode, age colours, retention and visibility; their popups and trails say *via APRS*. Positions heard on RF are preferred over internet-only ones (an RF position up to 2 minutes older wins), and **Config → APRS → Live location** can ignore internet-only positions altogether. Deliberately vague positions (APRS position ambiguity of 10 minutes or more) aren't used. A position from the person's device in the last 2 minutes wins over APRS, Home and Work keep them at their saved place, and Offline becomes Mobile when they're heard. Profile callsigns are unique per account but not verified against the FCC (that comes with the ULS sync), as with net check-ins.

**APRS messages and bulletins (FR-175 to FR-177).** Receive-only like everything else: nothing is answered or acknowledged, so senders' radios report messages as not delivered. Set them up in **Config → APRS → Messages and bulletins**:

- **Watched callsigns** (e.g. the club call): messages addressed to them, sent from anywhere, exact SSID or any. Each has *who sees them* (administrators; net managers; net control; or all registered users) and an optional Slack channel.
- **Personal messages:** each person can choose *APRS messages: to me / from me / both* in Places → Location tracking, for their own callsign and the same SSIDs as live location. Only they see them; messages to them also come as a Slack direct message from the app when they've linked Slack.
- **Bulletins** (`BLN0`–`BLN9`, `BLNA`–`BLNZ`, groups like `BLN1ARES`) from senders last heard in your area, or watched; optionally only some groups, or ignoring some; shown to all registered users and/or posted to a Slack channel. NWS bulletins relayed over APRS are skipped (the app gets NWS directly).
- **Retention:** the app keeps its copy 30 days by default (1 to 365), deleted nightly; the monitor keeps them for its retention (at most 72 hours).
- **Mic-E emergencies:** *Highlight on the map and post to Slack* posts once an hour per station reporting Emergency or Priority, to the channel you choose.

The monitor's APRS-IS filter grows to ask for these from anywhere: `g/` (messages addressed to watched or opted-in callsigns, and `BLN*` when bulletins are on) and `b/` (what opted-in people send). Every 30 seconds (Config → Polling → *APRS messages and bulletins*) the worker files what the monitor kept. They're on the **APRS msgs** page (top bar, for people with something to see) and, while a net is open, in the net page's checklist panel (last 2 hours). Slack channels take a channel ID (`C0123ABCD`) or `#name`, and need the Slack bot (Config → Slack); webhook delivery can't choose channels or send direct messages.

**APRS weather and telemetry (FR-178).** APRS weather stations, CWOP included, report wind, gusts, temperature, rain (last hour, 24 hours, since midnight), humidity and pressure. **Config → APRS → Weather and telemetry**: *latest reading only* (default; one row per station), *with history* (a row per station at most every 10 minutes, for 24-hour charts in the popups) or off. The **APRS weather** map layer shows a temperature label and a wind arrow (pointing where the wind blows) for each, readings in its popup; off by default, or on by default if you choose. *Keep telemetry* stores each station's latest telemetry (mostly digipeater and iGate battery voltage and solar charge), decoded with its own PARM / UNIT / EQNS / BITS definitions, shown under the station's popup once *Trail* is clicked.

**APRS power and coverage (FR-179).** Signs of *possible* power outages and lost APRS coverage, never confirmed. The monitor learns each station's usual time between packets and its supply voltage (telemetry, or "13.8V" in a comment), and every 5 minutes works out: **low voltage** (at least the drop, default 1 V, below its normal; by time of day for solar sites), **on battery** (a telemetry bit named AC / MAINS / PWR / GRID / POWER off, or a keyword such as ON BATTERY in a comment or status), **silent** (a home, weather, digipeater or iGate station, or one you always watch, not heard for 3 times its usual interval and at least 30 minutes), **possible outage** (3 or more silent stations within 15 km, at least 40% of the usual stations there) and **iGate silent** (the RF stations it passed on lose coverage). If stations stop everywhere at once, or nothing is heard for 5 minutes, it's our feed: Status → *aprs_coverage* says so and nothing is reported. Shown on the **APRS power and coverage** map layer; new possible outages and silent iGates are posted once to the Slack channel you choose (again after 6 hours if still there). **Config → APRS → Power and coverage** chooses the signals, the drop, the cluster size, the silence multiple, the keywords and stations to always watch. What it learns is kept in the listener's memory, so after a restart it needs about a day to learn each station's normal again.

### Disk and backups

The monitor keeps at most 72 hours. History is kept in hourly partitions dropped whole as they age out; a station gets a history row only when it moves more than 50 m or every 10 minutes. Raw packets are never stored (the last 500 are held in memory for *Recent packets*). Rough sizes for 72 hours of full history: one CWA about 100 MB, a busy severe-weather day about 450 MB, several CWAs about 1.8 GB, the whole US 5 to 9 GB. Over `APRS_SIZE_CAP_GB` the monitor drops the history and keeps last positions only for 24 hours, and Config → APRS says so.

The APRS tables are **unlogged** (no write-ahead log, so they don't add WAL churn to a shared Postgres): after a crash, though not a normal restart, they come back empty and refill within minutes. Everything can be rebuilt by listening again, so **leave the `aprs` database (or the separate server's volume) out of backups**; back up only the app's database.

## FCC ULS data (amateur and GMRS)

Amateur radio licenses, and GMRS licenses if you choose, come from the FCC's Universal Licensing System (FR-24 to FR-26, FR-10): callsign, licensee, operator class (amateur), expiry and mailing address. They're public FCC records. It's **off by default**; turn it on in **Config → Map → FCC ULS Data**, then tick amateur, GMRS or both.

**What it downloads.** The FCC only publishes national files:
- **The full file** (`l_amat.zip`, about 190 MB) is loaded weekly by default, and only when the FCC has a newer one.
- **Daily change files** (a few KB each) are applied in between.

Every active license in the country is kept: about 820,000 rows, roughly 300 MB in the database.

**GMRS** works the same way, with its own files (`l_gmrs.zip`, about 57 MB, and daily `l_gm_<day>.zip`). That's about 490,000 more licenses, roughly 175 MB more. Turning a service off removes its licenses at the next hourly run. Changing which states are mapped never needs another download. A full load takes under a minute.

The FCC publishes once a day and rate-limits its file server, so the job asks it **once a day**: it runs hourly (Celery beat), but asks the FCC only at the first run after 16:00 UTC, when that day's files are out. Each check is one request per new file. The day's new daily file is worked out from the date and downloaded directly. The full file's date is checked only when it's due (weekly). That's one request a day per service, plus two a week for the full file. More than 6 days behind, it loads the full file instead. Every run does up to 20 minutes of geocoding, showing its progress on the Jobs panel as it goes. Addresses with a fix aren't geocoded: their fix is applied directly. If the worker is restarted mid-run (a deploy does that), the run is marked *Interrupted* and the next one carries on; the job lock frees itself within 30 minutes. *Stop* on the Jobs panel ends a run after its current batch, and *Release a stuck job* frees one at once. How long a geocoding run may take is a setting (default 20 minutes).

The **ZIP code centres**, the fallback location for anything not found and for PO boxes, are Census data, loaded by their own hourly Census job if they're missing (status in Config → Reports).

Requests to the FCC are spaced a second apart. If the FCC answers "too many requests", nothing more is asked until its cooldown ends; Config → Status shows it under *FCC ULS files*. *Run now* always asks, unless a cooldown is running. `manage.py uls_sync` runs the same by hand (`--full`, `--daily`, `--geocode`, or `--file l_amat.zip` for a file you've downloaded; the service and kind follow the FCC's file name, or give `--service gmrs` / `--daily-file`). `ULS_BASE_URL` points at the FCC's files.

**If the FCC refuses your server (HTTP 403).** The FCC's file server sits behind Akamai, which turns away some hosting providers' address ranges; the run then says *The FCC is refusing this server's address*, and the app stops asking for a while (30 minutes, doubling up to 4 hours). Load the files by hand instead: download `l_amat.zip` (and `l_gmrs.zip` if you keep GMRS) on another computer from `https://data.fcc.gov/download/pub/uls/complete/`, then upload it in **Config → FCC ULS Data → Load a file by hand**. It goes up in small pieces, so your reverse proxy's request size limit needn't change, is checked and loaded in the background, and shows under Jobs. Daily change files (`uls/daily/l_am_mon.zip` …) can follow, oldest first. Set *Get the files* to **By hand only** so the hourly job stops asking the FCC; it keeps geocoding. Uploads are kept in the media volume until loaded (unfinished ones are deleted after 6 hours). You can also ask the FCC to unblock your address, quoting the *Reference #18…* from its Access Denied page.

**Geocoding.** Only the states you choose are placed on the map. The default is your NWS offices' states; you can also choose every state. Addresses are looked up in this order:
1. an administrator's fix;
2. the cache: an address is looked up once, whatever its spelling, so a refresh only looks up new and changed addresses;
3. the US Census batch geocoder;
4. OpenStreetMap Nominatim for Census misses, if you turn it on (at most 300 an hour, since its policy discourages bulk use);
5. the ZIP code centre, marked approximate. **Load the ZIP code centres** in Config → Reports first.

PO boxes, however they're written (PO Box, P.O. Box, P O Box, P. O. Box, Post Office Box, POB), are never sent to a geocoder. They go straight to their ZIP code centre.

A typical state takes a few minutes the first time.

**Address problems** (Config → Map → Address problems) lists addresses the geocoders couldn't place, and PO boxes whose ZIP has no centre, one row per address, filterable, with CSV export. For each you can:
- correct the address (it's looked up and shown on a map before saving);
- pin it on the map: click the spot, or paste coordinates copied from Google Maps (right-click the spot there and click the numbers to copy them);
- accept the ZIP centre;
- leave it off the map.

A fix is kept by the address as filed with the FCC, so it comes back on every refresh until the licensee corrects it there. The list sorts by any column and comes in pages (50, 100, 200 or 500 addresses a page; *All on this page* ticks a page's worth). You can tick rows to **ignore** them (off the list, nothing else changes; *Show ignored* brings them back) or to **pin them all to one place**, such as a post office, found by typing its address or clicking the map.

**Looking addresses up with another geocoder.** On Address problems, tick addresses and choose *Look up ticked with*: Geocodio, Geoapify, the US Census, **Photon** (OpenStreetMap data like Nominatim, but forgiving of typos and loose spellings; no key or account), OpenStreetMap Nominatim (Photon and Nominatim at most 100 a time, as they allow one request a second) or the local TIGER geocoder (when loaded). Up to 500 at once, in the background; the result is under Jobs (*Manual lookup*). What's found goes into the geocode cache like any other answer, so it's never asked again, and those licensees move on the map and leave the list; a miss changes nothing. Addresses with a fix and PO boxes aren't sent. **Geocodio** (US addresses, rooftop-level) is free for 2,500 lookups a day, and its terms let you keep the results: make an account at geocod.io, create an API key, and paste it under Geocoding in Config → FCC ULS Data (stored encrypted). Lookups stop at the daily limit set there (2,500 by default; 100, 500 or 1,000 to keep some back), counted per UTC day. **Geoapify** (OpenStreetMap plus other address data) is free for 3,000 lookups a day, commercial use included, with credit: make an account at geoapify.com, create an API key, and paste it beside Geocodio's (limit 3,000 by default, or 500 or 1,000). The map's operator pop-ups say *Powered by Geoapify* for addresses it found. Only building-level matches with confidence 0.8 or better, near the filed ZIP, are kept. `GEOCODER_GEOAPIFY_URL` points at its API (default `https://api.geoapify.com/v1`). `GEOCODER_GEOCODIO_URL` points at its API (default `https://api.geocod.io/v2.2`), and `GEOCODER_PHOTON_URL` at a Photon server (default komoot's public one, `https://photon.komoot.io`, which asks for fair use; you can run your own). Photon answers are kept only at house level, in the US and near the filed ZIP code.

**Moving fixes between sites:** *Export all fixes* on the Address problems page (JSON, or CSV for editing in a spreadsheet), then *Import fixes* on the other site; it takes either. Fixes are matched by the address exactly as filed with the FCC, which every site sees the same. Choose what happens when a fix exists on both: newer wins (recommended), keep this site's, or use the file's. Rows written by hand (CSV rows, or JSON objects in a `fixes` list) can give `callsign` instead of `address_key`, with `fix` (correct, pin, zip, hide or ignore), and `corrected_address` or `latitude` and `longitude`. To fix an address that was found but put in the wrong place, open the license by callsign there, or use *Correct location* in the map popup (administrators, when `ADMIN_BASE_URL` is set).

**Callsign checks.** With the FCC data loaded, every callsign the app shows (profiles and the directory, net rosters, storm reports and the report log, and map pop-ups) gets a mark, for everyone who sees it: ✅ an active license, ❌ cancelled, expired, terminated or no license on record, ‼️ pending legal status or termination pending (the nearest the FCC data comes to a suspension; enforcement actions aren't in it), and ⏳ in place of ✅ for a license expiring soon (within 30 days by default; *Callsign checks* in Config → FCC ULS Data sets 60, 90 or off). Hover for details. On the map, APRS stations, storm reports and net stations whose callsign is ❌ or ‼️ carry it as a small badge on the marker. A service you don't keep gives no mark. The newest inactive license per callsign is kept alongside the active ones, so the first full load after upgrading adds them. When the first or last name on a member's FCC license isn't in the name they registered with, their profile shows the FCC's name under theirs, for a person to judge.

**The map layer**, *Amateur operators (FCC)* (*Radio operators* with GMRS, with Amateur and GMRS filters; GMRS markers are teal), shows licensees from the zoom level Config sets (5 to 12, default 9, or any zoom). Zoomed out, or where a view holds more than 3,000 operators, they're grouped into count bubbles; click one to zoom in. That works even with every state geocoded. Popups show the mailing address with a Google Maps link. For a PO box, the link is *Find the post office*, a search for "City, ST ZIP Post Office"; it's on Address problems, the fix page and the pin-several page too. Zoomed out, operators are grouped as Config chooses:
- **Shaded areas** (default): counties, then ZIP codes from a zoom you set, shaded by how many operators each holds, then single markers from another zoom you set. Click *Load the boundaries* once first. That's the Census county and ZIP code files, about 80 MB downloaded and about 115 MB stored; `ULS_COUNTY_URL` and `ULS_ZCTA_URL` point at them. Until they're loaded, count bubbles are used.
- **Show as** (administrators only, on the map): under the layer in the map's Layers panel, administrators can override the zoom rules: *Counties*, *ZIP codes* or *Single operators* at any zoom (up to 25,000 a view). Each administrator's choice is kept in their browser.
- **License counts** (public site, Statistics → Licenses; public whenever the FCC data is on; the tables sort by any column): active amateur and GMRS licenses by county and by district, with a CSV download. It needs the county boundaries loaded, and counts only the geocoded states.
- **Count bubbles.**
- **Off:** single markers, at most 3,000 per view. Config also sets:
- who sees it (signed-in users by default, everyone, or administrators only);
- whether it's on by default;
- whether ZIP-centre-only operators show.

**Job monitoring** is on the same Config page:
- every run's duration, result and counts, including geocoding errors and what's still waiting;
- a per-state table;
- *Run now* buttons.

### Local TIGER geocoder (optional)

For a server with room to spare (each state's data takes about 1–3 GB, the biggest 5–8 GB), addresses can be looked up locally instead of by the US Census service: no outside calls, no rate limits, and it keeps going when Census is slow. Leave it out on small servers; nothing changes there.

1. Add `tiger` to `COMPOSE_PROFILES` in the env file (e.g. `COMPOSE_PROFILES=tiger`, or `aprs,tiger`) and deploy. The `tiger-setup` service creates a database named `tiger` (`TIGER_DB_NAME`) on the stack's Postgres server with the TIGER geocoder extension (in the database image, `docker/db`; pinned to 2025.2). It sets that database's search path to include the geocoder's schema, and runs again harmlessly on every deploy.
2. **Config → FCC ULS Data → Local TIGER geocoder → Load**: downloads and loads the TIGER/Line data for the states chosen under Geocoding (the nation tables first), one state at a time, in the background. Progress is under Jobs; Stop takes effect after the state it's on, and the next Load carries on from there. Each state's downloads (under `TIGER_STAGING`, the container's temporary folder by default) are deleted once it's loaded. From the command line: `docker compose exec worker entrypoint manage tiger_load` (or name states: `… tiger_load TN KY`).
3. Under **Geocoding**, pick **Local TIGER geocoder, then US Census for its misses** and save. Addresses already placed at a ZIP code centre in a newly loaded state are looked up again.

Census publishes new TIGER/Line files each year; when a PostGIS upgrade moves the TIGER year on, the panel says so and **Reload everything** brings the data up to date. To take the component out, remove `tiger` from `COMPOSE_PROFILES` (the geocoder setting goes back to US Census) and drop the `tiger` database if you want the space back.

## People positions

Config → Map → **People positions** turns on a map layer and GR placefile of where people probably are (FR-183): each person's newest APRS, Spotter Network or app position from the last 2 hours (1–3 in Config), else their Home (members who allow it in Places → Home & Work), else their FCC license address. The layer's Show choice defaults to *Everyone* (licensed or not: the newest of Spotter Network, APRS and the app, else Home, else their callsign's FCC address), *Everyone heard from in the last 24 hours*, or one group: licensed, amateur, GMRS or no license. Everyone shows FCC addresses at any zoom (at most 100,000 a view by default; Config can set no limit, which is slow with over a million licenses), and its placefile has no distance limit. A member whose app status is Home or Work counts as there as of when the app last saw them. It's off by default, and for administrators only unless you widen it.

- **Spotter Network:** add Spotter Network's GR placefile as a live URL placefile (Config → Placefiles), with your Spotter Network application ID if you have one: that feed includes spotters' email, phone and callsign when they share them, which is how they're matched to members (callsign, then email, phone, name). The layer only reads the site's stored copy; it's refreshed at the placefile's own refresh time while anyone uses it.
- **APRS** needs the APRS monitor (above); **FCC addresses** need the FCC ULS data; licensees whose address isn't located (states not geocoded, or not yet) are placed at their ZIP code centre, which needs the ZIP code centres loaded (Config → Reports).
- **Placefile links** are in each allowed person's Places → Placefiles for GR2Analyst, one for everyone, one for the last 24 hours, and one per group (licensed, amateur, GMRS, no license). Home and FCC addresses are included only near where GR2Analyst is looking (50 miles by default, at most 5,000 people).

**Who's inside an alert** (FR-184): every active alert's pop-up lists the people (from this layer, when it's on), members' Home and Work (those who allow their Home here) and place-list places inside its area. Include a public place list in Config → Place lists (*Include in alerts*); members include their own lists on each list's page. To list them in the Slack alert posts too, tick *Alert lists → List them in the Slack alert posts* on the People positions page (off by default: everyone in the channel sees the names). **My Alerts** on the home page shows the alerts and outlooks where the app thinks each signed-in person is (their newest position; after an hour, or their own limit, their FCC license address, else their Home or Work). Members choose in Places → Location tracking which alert types send them a Slack direct message when they're inside one (Tornado Warning by default; needs bot delivery and a linked Slack account), and can turn on pop-up notices for new My Alerts and APRS messages. To try all of this, make a **test warning** in Config → Slack Streams → *Test warnings*: centre the map on an address, a member's callsign or coordinates and click the corners of the area (or leave it undrawn for a storm shape around that spot), then pick an alert type and length, and whether only you or everyone signed in sees it; it's marked TEST everywhere and can optionally be posted once to the alert channel. The list beside it says whether you're inside and will get the direct message and pop-up, or why not. Direct messages land in the Slack app's Messages tab: if your app was made from an older manifest, download it again (Config → Slack Streams → Delivery) and paste it into the app's settings to turn that tab on.

**Slack alert cards** (FR-185): alert posts come as a card with a bar in the alert type's colour, the key facts in two columns and buttons (*Open on map*, *Who's inside*, *Report*, *NWS text*). The map buttons link to `PUBLIC_BASE_URL/?alert=<id>`, so set `PUBLIC_BASE_URL`. In Config → Slack Streams → *Alert cards* you can go back to the **Classic** layout, show watches and advisories with a thumbnail map, allow members to be @-mentioned when they're inside (each member opts in under Places → Location tracking), and start chosen alert types with @here. The buttons only open links, so the Slack app needs no interactivity set up. A card's map can't be an uploaded Slack file (Slack doesn't show those inside the coloured bar), so with the card layout alert maps are published at `PUBLIC_BASE_URL/relay-maps/…`, as webhook posts' are, and Slack must be able to reach that address; they're deleted after 60 days. Who's inside comes last on a card, so a long list folds under Slack's *Show more*.

## Net control

The **Net** link in the top bar (signed-in, approved users) opens the net pages. It shows a dot while a net is active, and the home page's bottom panel shows that net's latest log lines.

**Who can start a net.** Only one net is active at a time. The person who activates it becomes the net control station (NCS) and needs a complete profile, plus, for an amateur radio net, a callsign they may use, and for a GMRS net, a GMRS callsign (see *Service, type and operating callsign* below). By default:
- while a watch or warning is in effect for one of the site's CWAs and no net is active, any approved user can start one;
- people with the **Net control** role can start one at any time and can **Take over NCS** from whoever is acting. Administrators always can.

**Roles** are set on **Config → Accounts → People and roles** (search by name, callsign or email):
- **Role**: administrator (the admin panel, with every permission in Data admin as a superuser has, and every Config page), moderator or standard. You can't remove your own administrator role, or the last administrator's;
- **Net control** (see below);
- **Public safety / EMA / NWS**: for emergency management, public safety and NWS staff. They, net control and administrators see the *injuries and fatalities* section and the sender's phone on a storm report, and get a **Report log** tab: every spotter report in a date range, with dispositions, contacts and injuries / fatalities, exportable as CSV or GeoJSON. The role adds no moderation, net control or admin powers.
- **Developer**: may make API keys for the read-only API (see *Read-only API* below). It gives no other powers.

**Public safety role by email domain** (Config → Accounts). People with a *verified* email address in a trusted domain get the Public safety role automatically: when Google, Microsoft or Slack vouches for the address at sign-in, when they confirm an address by email, or when you approve them. The default domain is `.gov` (any address ending in .gov). Add full domains such as `ema.example.org` for agencies that aren't on .gov. Choose whether that only gives the role (the account still waits for approval; the default), gives the role and approves the account, or is off. A waiting request with such an address shows a **Public safety** chip. The role is never removed automatically.

**Coordination districts** (FR-76 to FR-78). **Config → Organizations** (*Organizations & districts*): add the sponsoring organizations (clubs, ARES groups, county EMA nets; name, short name, notes; hide one that's no longer active, or remove one nothing uses), then choose one: give it **roles** of its own, with its own titles (e.g. Section Emergency Coordinator; an account, a contact or *Vacant*, like coordinators), and add its districts (name, code, and a colour from the picker or a hex code), then on each district tick its counties (the counties of your CWAs; a county another of that organization's districts has is shown and can't be ticked) and add coordinators with a title, for the whole district or (under *For*) one of its counties, a county coordinator. Tick **Vacant** for an empty post: whoever you fill in is then shown as its contact (the person covering it further up the chain), or leave them out for just *Vacant* (*Mark vacant* / *Mark filled* on the list changes it later). A coordinator is an account here (callsign, username or email; their profile's phone and email are used) or someone without one (name, callsign, phone, email). Different organizations can divide the same counties differently. A district's outline is drawn from the counties' NWS shapes after saving (*Redraw outline* to do it again). People see them on the home and net maps in Layers → **Districts**: tick the organizations, and under *Show* the levels: **Organization area** (its whole area, with its roles), **Districts** (on by default; each district's own coordinators) and **Counties** (each county with its county coordinators, or the district's when it has none; county names appear zoomed in). They're also on the **Districts** page (from the Directory), and as three GR2Analyst placefiles: *Organizations*, *Coordination districts* and *District counties and county coordinators*. Coordinators' phone numbers and emails show only to signed-in, approved people; the placefile has names only.

**Key points** (FR-17). On a net's page, net control can mark the net's ICS sites on its map: **Incident Command Post, Staging Area, Base, Camp, Helibase, Helispot, Emergency Operations Center, Shelter, Medical / triage, Rally point** or **Other**, each with a name (e.g. *Staging A*) and optional notes (who's there, access, channel). Set one from an **address** (looked up with the site's geocoders), a **📍 pin** on the net map, or an **⬠ area** drawn on it (click the corners, then *Finish*; *Undo* takes the last one back, Esc cancels). **Move / change** puts it somewhere new (or keeps the spot and changes its name, type or notes), and **Remove** takes it off the map. Each is a net log line (*Key point*), with a 📍 that shows the spot on the map. They show on that net's map only, as a badge in the type's colour (an area also as a dashed outline), under the **⚑ Key points** tab; removed ones are kept with the net's record.

**Storm report details.** On the map, a signed-in, approved user's report popup shows who sent it (name, amateur callsign, GMRS callsign, DMR ID and public safety radio ID, from their profile) and a **Full report…** button that opens everything in the report: observations, notes, time (and the zone it was entered in), place and coordinates, source, the alert it was filed from. The injuries and fatalities section, the sender's phone and third parties' phone numbers appear only for net control (role holders, administrators and the acting NCS) and the Public safety / EMA / NWS role. Signed-out visitors see only the map's public summary. Net control's report queue has the same **Details**.

Give or remove the role on **Config → Nets → Net control role** (type a callsign, username or email; the list shows everyone who has it), or per person on **Config → Accounts**. **Config → Nets** changes who may start a net without the role (approved users while a watch or warning is active / any approved user / role only), how often open net screens refresh (3–15 s, default 5), how many checked-out stations are listed, and the station ID reminders: amateur radio nets (every 5–30 minutes, default 10, or off) and GMRS nets (default 15). Chat nets have none. **Net notices go to** (default Off) picks a relay stream whose Slack channel gets a post when a net is opened (with a *Join the net* link), secured or cancelled, and when a scheduled net is cancelled ahead or put back on; set up the stream's channel (bot) or webhook on Config → Slack Streams first.

**Service, type and operating callsign.** Starting a net asks how it's held (**Amateur radio**, **GMRS** or **Chat**), its **type** and, when there's a choice, the callsign to **operate as**. Taking over NCS asks the same. The net keeps both the person and the callsign; the log and header show the callsign, and the activation line names who operated it when it isn't their own (e.g. "NCS K4NWS (operated by NZ2O)").
- **Net types** are edited in Data admin → *Net types* (label, order, active). Seeded: Check-in, Weather / SKYWARN, Training, Emergency (ARES / RACES), Traffic, NTS traffic, Public service event, Tactical, Rag chew, Swap / trade, Other. Nets started before this are Weather. A type used by a net can't be deleted; untick *Active* to retire it.
- **Amateur radio:** everyone may operate as their own callsign. To let people use a club or office callsign (e.g. K4NWS), add it in Data admin → *Callsign authorities* (or, as an administrator, on the public site at `/net/callsigns/`), with a **trustee** (an account). Each callsign is an **allow list** (only the people listed may use it, each from a start date to an optional end date) or a **deny list** (anyone with their own callsign may use it, except the people listed while their dates are current). The trustee always may use it. Trustees see an **Authorizations** tab in the top bar listing their callsigns (one person can be trustee of several): add a person by callsign or username with dates, **End** an entry (it stops at once: its last day becomes yesterday; one that started today or hasn't started is removed), switch allow / deny, and name **backup trustees** to delegate the list. Backup trustees get the same tab and keep the list, but don't get to use the callsign (unless they're on it) or change the backups. Only administrators add or remove callsigns and set trustees.
- **GMRS:** NCS and check-ins use GMRS callsigns from profiles. Immediate family using the license holder's callsign enter it with their unit number on their profile (WRQB638/2); it's self-declared, not checked.
- **Chat:** a net held in text (e.g. Slack or another chat). No callsigns: NCS is the person's name, and stations are checked in by name (several separated by commas); a name that matches exactly one account's full name or username is linked to it. No station ID reminder.

**Before the first net**, in Data admin:
- **Sponsoring organizations** (optional);
- **Repeaters**: callsign, frequency, offset, tone and an optional location for the map. Each one's **last used** time fills in by itself: the newest of a check-in on the air to a net on it (or a station saying it's moving to its frequency) and an APRS station near it beaconing its frequency, from radios that send the frequency they're tuned to (Config → APRS → *Repeaters last used*: on or off, mobile stations only or all, how near; default on, mobile only, 80 km). Net use counts at once; APRS is checked every 5 minutes (Config → Polling). It's shown on the map, in the repeater list when starting a net (with who) and here;
- **Activation checklists**: one default is seeded (announce the net open, assign a backup NCS, read the active warnings, confirm liaison to the NWS office, closing announcement); an organization can have its own;
- **Disposition reasons** (*For*: not relayed / rejected). Not relayed: duplicate, couldn't verify, below reporting criteria, outside the net's area, spotter retracted, didn't have time, couldn't reach NWS, and other (needs a note). Rejected: low quality, false report, safety concern, spam, and other (needs a note).

**Scheduled nets.** **Nets → Net schedule** (public site) lists scheduled and recurring nets: add one with its name, service, type, organization, area, repeaters, planned NCS (callsign or username) and the callsign they'll operate as (checked against their authorizations), the first date and time and its time zone, length, and how it repeats (once, daily, weekly on chosen days, monthly on the same date, monthly on the 2nd Thursday / last Saturday style). Choose what happens at the start time: **open it waiting for an NCS** (the default: the net opens with no NCS, shows *WAITING FOR NCS*, and anyone who may start a net presses **Take NCS** on it, which makes them NCS and the net active; if no one has by the end of its length, it's cancelled by itself), **open it on standby** with the planned NCS, who presses Activate (waiting for an NCS instead if they can't operate it), or **only list it** (the Nets page shows it as NOW with an **Open…** button that fills in the start form). Nothing opens while another net of the same organization is open (several nets can be open at once, one per organization and one with none); the schedule shows why. The Nets page's Upcoming list has **Cancel** for one coming net (its planned NCS and schedule keepers): it doesn't open and no reminder goes; **Put back on** undoes it. An open net no one has checked in to can be cancelled from the net screen (**Cancel net**). Each open net has a **check-in link** (net screen → 🔗 *Check-in link*, also in the net-opened Slack notice): anyone signed in and approved can check themselves in by name, no radio needed; on a radio net they show as *online* until net control checks them in by callsign. For a **Slack reminder**, give the minutes before and the relay stream whose channel gets it (bot or webhook, as configured); it includes a **Join the net** link (the net's page once it's open, else the Nets page), so set `PUBLIC_BASE_URL`. A background job checks every minute; a net is still opened up to 30 minutes late, e.g. after a restart. While no net is open, the home page's Net log pane lists the next 10 scheduled nets. Who keeps the schedule: administrators and **Net Managers** (Config → Nets → *Net Manager role*; a Net Manager is also net control); while no one has that role, members of the Net control role.

**Standby.** A net is opened **Active** (running) or **On standby** (open but not running yet, e.g. during a watch: stations can check in and storm reports still join it). Net control switches it with **Stand by** / **Activate** in the header; both are logged, and making it active restarts the station ID countdown (there's none on standby). Only one net can be open, active or on standby. The top bar's Net link shows a dot while one is open (grey on standby), and it, the home page's Net log panel and the Nets page update by themselves within about 15 seconds when a net is opened, changes status or is secured.

**Running a net.** On the Nets page, **Start a net** is folded away; click it to open the form (it opens by itself from a schedule's **Open…**). Opening one asks for a name, service, type, the callsign to operate as, active or standby, organization, repeaters and the area (CWAs, default all selected). On a **GMRS** net, the frequency box is a **channel** list instead: channels 1–22, and 15R–22R once per GMRS repeater in Data admin → Repeaters (a repeater whose output is a GMRS channel frequency, e.g. 462.6250 MHz for 18R), with its tone. Choosing a GMRS repeater when opening the net puts it on that repeater's channel. The net control screen has:
- a header with the NCS, active warnings in the area, station and report counts, elapsed time, *Take over NCS* and *Secure net*;
- **Frequency:** the frequency the net is on, shown in the header. Activation sets it to the first repeater chosen. Net control types a frequency in MHz (or picks a repeater from the list) and presses **QSY** to move the net, which logs "QSY from … to …", or **Mark** to set it without a QSY (e.g. to correct it). A frequency matching one of the site's repeaters shows that repeater's callsign, offset and tone;
- **GMRS channels on any net:** typing a GMRS channel in the frequency box (`ch 7`, `ch7`, `channel 18`, `GMRS 7`) marks that channel's frequency, shown as "462.7125 MHz · GMRS channel 7";
- **Off net frequency:** a checked-in station can tell net control it's moving off the net frequency: on the net page, type where (`146.52`, `ch 7`, or anything else, such as a talkgroup) and press **📻 Moving off frequency**. The roster shows "📻 Off net frequency → … since …" until they press **Back on net frequency**, which logs how long they were away. Net control can log the same for any station from the roster (**📻**, then **Back on freq**);
- **Station ID:** a countdown to the next station identification (10 minutes by default), next to a **✓ ID given** button. Pressing it logs the ID with the NCS callsign and restarts the countdown. It turns amber in the last minute and red, counting up as *OVERDUE*, once due. Everyone watching the net sees the countdown; only net control has the button;
- **Stations:** made for the keyboard. Type a callsign, **Tab** to the type buttons (Mobile, Mobile + APRS, Mobile + SpotterNetwork, Fixed, Standby, Portable, Short time; arrow keys or **1**–**7**), **Tab** to the place, **Enter**. The box clears, the cursor goes back to the callsign and the type stays chosen for the next station. Several at once: `KD4ABC, N4XYZ ma, W4QRS f Pelham City Hall` (keys `m`, `ma`, `ms`, `f`, `s`, `p`, `sh` after a callsign set its type; words after that are its place). APRS / SpotterNetwork just record that the station sends its position, for later use.
- **Regulars:** under the roster, net control's list of people who checked in to earlier nets of the same kind and aren't checked in now: the same net type and sponsoring organization, held in the same place (amateur radio: a repeater in common, else the same frequency; GMRS: the same channel), whatever the net was called. A–Z or **By county** (where they last checked in from, else their FCC license address). One click checks someone in as **F**ixed, **M**obile, **P**ortable, **S**hort **T**ime or **S**tand**b**y, with Mobile + APRS and Mobile + SpotterNetwork under **⋯**; the type they used last is highlighted. Someone who hasn't checked in for 90 days drops off: change the default in **Config → Nets** (30 to 365 days), and net control can change it for their kind of net from the list.
  - **Where:** type an address or place, or press **📍 Pin** and click the map. Places are remembered (Data admin → *Places*): a place looked up once isn't sent to a geocoder again, and a pin replaces the geocoder's guess for that text. A fixed station checked in with no place goes where that callsign last checked in from. Each roster row has the type buttons, **📍** to pin it, and **Out**; recent check-outs are listed below;
- **Map:** Warnings / Reports / Stations tabs (the net's reports as circles, stations as squares), plus the usual radar, CWAs and repeaters;
- **Storm reports:** reports sent while the net is active from inside its area join automatically (so do reports whose typed place couldn't be found); reports sent in the 30 minutes before activation are brought in too, and net control can add any report by its number. Each is marked **Relayed to NWS** (its Slack post says so), **Not relayed** with a reason, or **Reject…** with a reason (low quality, false report, safety concern, spam, other), which hides it from the map, the report lists and Slack. **Undo** puts a report back to new (and un-hides a rejected one);
- **Checklist** with progress;
- **Net log:** every check-in and out, status change, note, traffic (tick *Traffic*), report and checklist step, newest first in UTC. Type a station callsign (optional) and the entry, then Enter.

**Net report.** The net header's **📄 Report** (and *Report* beside each past net on the Nets page) opens the after-action report: the net's facts, a summary, NCS shifts, stations, storm reports and what became of them, traffic, the checklist and the full log, in your time zone. **Print / Save as PDF** prints it cleanly; **Download text** gives a plain-text copy for e-mail and **Download log (CSV)** the log for a spreadsheet. Anyone who can see nets can open it; injuries / fatalities show only to those allowed to see them.

**Statistics** (top bar). Who sees which tab (owner request 2026-12-18): **Nets**, **Alert relay** and **Licenses** are public, for anyone signed in or not; **User activity** and **Spotter training** are for moderators, Net control (and Net Managers) and administrators; **Moderation** is for moderators and administrators. Suspended accounts see none. Each tab covers a date range, except Spotter training and Licenses, and exports CSV with times in your time zone.
- **Nets** (public): the nets in a date range, with hours, NCS, check-ins, unique stations, repeaters and storm reports, totals, and each repeater's use.
- **User activity** (moderators, Net control, administrators): per person, the reports they sent and what became of them, nets checked into, NCS hours, sign-ins, days active, and last sign-in and last seen. Signed-in time counts only sessions people signed out of, since a session that simply expires leaves no sign-out.
- **Alert relay** (public, FR-74): from the Slack post log, test messages left out.
  - Posts by action (new, updated, cancelled, expired, manual) and how many failed.
  - The delay from NWS or SPC issuance to the Slack post: median, 90th percentile and worst. Only automatic posts that went through count, since manual re-posts are late on purpose.
  - Breakdowns by stream and by alert type, the 20 slowest posts, and recent failures with their errors.
- **Moderation** (administrators and moderators, FR-73):
  - What's waiting now: reports sent without an account, and Code of Conduct flags, each with the age of the oldest.
  - For the range: how many were approved or rejected, and how long moderation took.
  - Rejected reports by reason (the reason net control or a moderator chose), and flags by reason with how many were hidden, dismissed or are still open.
- **Spotter training** (moderators, Net control, administrators; only administrators change its settings; FR-72):
  - Who's listed: approved accounts with training recorded, marked trained, or that sent a storm report in the last year.
  - Each is shown as overdue, due soon, not recorded or current, from the latest training date on their profile.
  - How long training stays current (1 to 5 years, default 2) and what counts as "due soon" (30 to 180 days, default 90) are set on the page.

**Secure net** checks everyone out and ends it; the net log stays readable from the Net page, and reports can still be dispositioned by role holders and anyone who was NCS on it. When an account is removed, its name is taken off net rosters; callsigns stay in net logs as the record of what went out on the air.

## NWS alerts and Slack relay

Everything here is configured in the admin panel's **Config** pages (`/config/` on the admin service): **Status**, **Slack Streams** (Delivery Configuration, CWA Streams, National Streams, Test messages), **CWAs** and **Polling**. The Config top bar groups its pages: **Status**; **Alerts** (Slack Streams, CWAs, Polling); **People** (Accounts, Sign-in); **Reports** (Reports, Photos); **Nets**; **Map** (Map, GR Placefile Streams); and **Data admin**. Each page keeps its own address.

1. **CWAs:** add each NWS office by its 3-letter code. The app checks the code against api.weather.gov and loads its counties and zones. Turn on the offices to poll and relay, and make one primary. **Pause** an office to stop it for now, or **Remove** it: an office nothing has used yet is deleted; one with alerts, products or reports on record is taken off the list with its history kept, and adding the code again brings it back. Either way its still-active alerts leave the map and home page right away and nothing new is posted for it (existing Slack posts still get marked when they expire). Removing the primary office makes the next one primary.
2. **Slack Streams → Delivery Configuration:** choose the delivery method:
   - **Bot token (recommended):** posts are edited in place when alerts are updated, cancelled or expire, with a threaded reply. Map images are uploaded to Slack.
   - **Incoming webhooks (fallback):** for workspaces that can't install an app. Updates become new posts. Map images only appear if `PUBLIC_BASE_URL` is reachable from the internet.

   Download the app manifest from that section, create the app at `api.slack.com/apps` → **Create New App → From a manifest**, and install it. Then paste the `xoxb-` token and press **Verify**.
3. **Slack Streams → CWA Streams:** **NWS alerts** (plus HWO/FTM/PNS if ticked), **Local Storm Reports**, and **unconfirmed spotter reports**. Streams can share a channel or use separate ones.
   - For each stream, set the channel ID (bot mode) or webhook URL (webhook mode), and optionally which alert types to include.
   - **Split by CWA** (FR-151): tick it on a stream to give each selected CWA its own channel (or webhook) for that stream, e.g. `#bmx-warnings` and `#hun-warnings`. A CWA left blank uses the stream's channel, so you can split just one office out. Alerts and text products go by their issuing office, LSRs by the reporting office, and spotter reports by the alert they were filed from, else the CWA their location is in. Updates and cancellations always edit the post where it was first made.
   - **Send test** checks the connection: on a split stream it posts to the stream's channel and to each CWA's own.
   - **Links on each alert post:** the NWS hazard page (while the alert is live), IEM's copy of the product text, IEM's VTEC event page, and for tornado, severe thunderstorm, flash flood, marine and dust storm warnings **IEM Cow** (how the office's warnings verified against storm reports over the warning's hours).
4. **Slack Streams → National Streams: SPC outlooks & discussions** (FR-57). It posts any SPC Day 1–3, Day 4–8 or fire weather outlook, and any Mesoscale Discussion, that **overlaps a selected CWA**.
   - Each outlook day is one post with a map of the risk areas over your CWA. Later issuances edit that post, with a thread reply only when the risk over your CWA changes.
   - Tick which products to include, and optionally raise the minimum Day 1–3 risk; the default "General thunderstorms" posts any overlap.
   - SPC watches already arrive on the alerts stream, through your local office.
5. **Re-posting:**
   - On **Status**, tick active NWS alerts or current SPC outlooks/discussions and press **Re-post selected as new**, or use the **Re-post all … as new** buttons.
   - **Slack Streams → Re-post everything as new** does all active NWS alerts and all current SPC products over your CWAs in one go.
   - Each becomes a fresh Slack message, handy when the original has scrolled away.
   - In bot mode, later updates, reissues, cancellations and expiries edit **every** copy, and the threaded reply goes on the newest.
   - If a closing edit (EXPIRED/CANCELLED) fails, the minute-by-minute sweep retries it, at most every 10 minutes, for up to 6 hours.
   - **From the history:** Status → **Alert history** lists alerts that have ended, for your selected CWAs (search by date, type, area or event ID). Tick some and press **Re-post selected from history**. Each goes out once, headed "📜 From the alert history … not in effect" with when it ended. It carries the alert's last full text and a map of its area without radar (which would be today's). Nothing later edits it.
6. **Turning a stream on baselines it:** alerts that are already active are *not* posted, only changes from then on. To post the current ones anyway, use **Post all active now**. If alert polling is down for longer than `RELAY_DOWNTIME_MINUTES`, enabled streams are re-baselined in the same way, and it is recorded under Events on *Status → Errors & warnings*.

**NWWS-OI (faster warnings):** api.weather.gov usually shows a warning a minute or more after the office issues it (one to three minutes measured on QA, 2026-12-06). NWWS-OI, the NWS's real-time wire, pushes it within seconds. In **Config → Polling**, open the **NWWS-OI** section, tick *Use NWWS-OI*, enter your NWWS-OI username and password (stored encrypted, like the Slack token) and save. The `nwws` service picks the change up within a minute; the same page shows whether it's connected and, for recent warnings, how much sooner they came than the API's copy.
- **What comes from NWWS-OI:** your CWAs' warnings, watches and advisories: every product that carries a VTEC code. That's the short-duration warnings (tornado, severe thunderstorm, flash flood, extreme wind, snow squall, dust storm, special marine) and the statements that update or cancel them; tornado and severe thunderstorm watches (from the office's watch county notification); and the winter, wind, heat, cold, fog, smoke, flood, fire weather, coastal, beach, marine and tropical products. Alerts without a VTEC code, such as Special Weather Statements and Air Quality Alerts, stay on the API.
- **Alerts in several parts:** a product often splits one advisory into parts, one per group of zones with the same wording, and the API publishes each part separately. The app now treats the parts as one alert: its area on the map and in Slack is all of them together, and it ends only when every part has ended. Its text is every part's from NWWS-OI, and the latest part's once the API's copy has arrived. That applies whichever feed brings it.
- **Text products from NWWS-OI too:** your CWAs' Local Storm Reports, Hazardous Weather Outlooks, Free Text Messages and Public Information Statements, the National Water Center's Area Hydrologic Discussions, and SPC's Mesoscale Discussions. Each is stored and relayed as soon as it's issued, exactly as a polled copy would be. While NWWS-OI is connected, their API polls only run as a backstop: storm reports and MDs every 10 minutes, the rest hourly. A copy the poll finds that NWWS-OI already gave (same product, office and issue time) isn't fetched or stored again. The graphical HWOs aren't on NWWS-OI and keep their usual poll.
- **The API is the fallback.** It keeps polling either way. When it brings a message NWWS-OI already posted, that post is edited in place with the API's fuller text: no second post, no thread reply (with webhooks, which can't edit, the first post just stands). Anything NWWS-OI misses, and everything while it's off, down, or the login doesn't work, is posted from the API as before.
- **Accounts:** apply on the NWS's NWWS-OI page (weather.gov/nwws). An account unused for a long time can expire; the page then says *login rejected* and the listener tries again every 15 minutes, or straight away when you save a new password. Ask the NWS to renew it.
- **Straight to Slack:** the `nwws` service posts these itself instead of queueing them behind the worker's polls; a post that fails (Slack down, rate limit) goes to the worker's queue, which retries it. From arrival to Slack takes about 2–3 s, nearly all of it drawing the map with radar.
- **Post the text first, add the map a few seconds later** (off by default, bot delivery only): a new warning posts the moment it arrives and the map is edited in after. Updates still wait for their map, so an existing post's map never blinks out. Webhooks can't edit, so they always wait.
- **Where each post came from:** every alert post (and update reply) has a line such as *📡 Via NWWS-OI, 6 s after issue* or *📡 Via the NWS alerts API, 1 min 35 s after issue*, so a late post explains itself. Once the API's copy has edited an NWWS-OI post, the line credits both.
- Only the selected CWAs' products are used; the server can be left at `nwws-oi.weather.gov`.

**Test messages:** **Config → Slack Streams → Test messages** sends a sample of any message type to its stream (or another you choose), built for the CWA you pick (default: the primary) and sent to that CWA's channel when the stream is split, for checking layout, maps, radar and destinations without waiting for real weather:
- any NWS event type, shown as new, updated, cancelled or expired;
- HWO/FTM/PNS text products (HWOs, and the National Water Center's AHDs, are always fetched for the home page and map; only ticked types go to Slack);
- an LSR, including a correction;
- an unconfirmed spotter report;
- any SPC outlook or Mesoscale Discussion.

Every test is marked **TEST MESSAGE ONLY**: a large header, a bold footer, the notification text, and a red banner on the map.

Test alert posts carry the *📝 Report what you see* link too (unless it's turned off on the alerts stream). A report filed from that link is a **test report**: the page says so, and the report is saved but labelled **TEST** in the recent-reports list, on the map, in *My reports* and in the admin panel. It is posted to the spotter stream marked TEST MESSAGE ONLY. Filter them in Django admin → Spotter reports with *Is test*.

**Radar status (FTM) and Public Information Statements (PNS):** tick them on the alerts stream to relay NWS radar outage/return-to-service notices and PNS products for your CWAs. Both are off by default.

**Alert maps:**
- Tornado-related alerts show storm-relative velocity from the nearest radar under the polygon. The post goes out at once with Level III; right after (bot delivery), a background job redraws the map with the nearest radar's newest **Level II** velocity, made storm-relative with the warning's own storm motion (*TIME...MOT...LOC*), and edits it into the post (no reply). It retries every 45 s, up to 4 times, while no Level II scan under 7 minutes old is available, then leaves the Level III map.
- Other alerts show base reflectivity: the nearest radar's for storm-based warnings, the national mosaic for watches and county/zone products.
- Extreme heat/cold alerts show no radar; instead, major cities are labelled with current and forecast temperatures (°F).
- Radar imagery comes from the Iowa Environmental Mesonet (`RADAR_TILE_BASE`, `RADAR_INFO_BASE`) while its newest image is under 7 minutes old; when IEM falls behind or its tiles can't be fetched, from the NWS GeoServer (`RADAR_NOAA_WMS_BASE`), which has no storm-relative velocity, so tornado maps then show base velocity. The caption names the source. The worker needs outbound access to both. If no radar can be fetched, the map goes out without it.

**Poll intervals:** **Config → Polling** shows how often each feed is checked (NWS alerts 30 s, LSRs and SPC MDs 120 s, SPC outlooks 120 s, HWO/FTM/PNS 900 s, expiry check 60 s by default) and lets you change them live, within per-feed minimums. **Fetch now** starts a feed at once, whatever its interval (surface observations and river gauges too, even if no one has their map layer on), e.g. to pick up a fix straight after a deploy. The `*_POLL_SECONDS` env values are only the defaults. Map images use OpenStreetMap tiles (`MAP_TILE_URL`), so the worker needs outbound access to the tile server.

**Rate limiting / upstream health:**
- **Status → Upstream APIs** shows, per API (NWS, SPC, IEM radar, Slack, the geocoders, and any other API called in the last hour), the last hour's calls, OK and not-modified responses, **429 rate limits**, server errors, other errors and timeouts.
- A 429 pauses calls to that API for its `Retry-After` (60 s if none is given, at most 15 minutes), and the scheduler skips the feeds that use it until the pause ends.
- Each pause is written to Events on *Status → Errors & warnings* and to the worker log.
- An **HTTP 403** from a public data feed means the source's CDN is refusing this server's address (SPC's has done this to some hosting providers' addresses). Retrying would only keep the block going, so the API is paused for 30 minutes, then 1, 2 and up to 4 hours for each block in a row. A successful call resets the count. Status → Upstream APIs counts these as *Refused (403)*, and Config → Polling shows the pause.
- **Status → Rate limits hit** keeps count for about a year: for the last 24 hours, 7 days and 30 days, how many times each outside API answered 429 (including the geocoders, placefile servers and photo links), and how many times this site turned a person away over one of its own limits. Those limits are each person's report-form location look-ups and My places look-ups per minute, and reports sent per hour, set in **Config → Reports** (defaults 30, 30 and 30). Each row shows when the last hit was and its detail: the API call, or the user name of the person turned away. A site limit that's never been hit still shows, with 0.
- The expiry check calls no outside API.

**Where SPC outlooks and MDs come from:** **Config → Polling → SPC outlooks and Mesoscale Discussions** sets a preferred source and a fallback: the Iowa Environmental Mesonet (IEM), then SPC itself (spc.noaa.gov), by default. IEM republishes the same outlooks and MDs. SPC's CDN refuses servers that ask it too often, so SPC is asked as little as possible: its outlook files are checked every poll from 15 minutes before to 45 minutes after each scheduled issuance, and otherwise once an hour per outlook (for an unscheduled update). With NWWS-OI connected (above), each MD arrives from it within seconds (product SWOMCD), and the MD poll runs only every 10 minutes as a backstop; while NWWS-OI is down, it runs every poll. The fallback is used only when the preferred source fails, for example while SPC refuses this server (above), and a feed whose sources are all paused waits. Each outlook's or MD's links still go to SPC's pages. From IEM, outlooks arrive a few minutes after issuance, have no forecaster name, and are drawn in SPC's usual colors. IEM is asked for outlooks at most every 5 minutes, and only when SPC's schedule says a new one is due. Config → Status shows which source the last poll used.

**SPC outlooks in Slack:**
- **One post per Valid period:** an issuance with a new Valid time (e.g. the 01Z Day 1 after the 20Z) is a new post, and older posts are left as they were.
- **Updates:** if SPC re-sends or corrects a product for the same Valid period, that post is edited and gets a "🔄 Updated by SPC" thread reply. The reply is also shown in the channel when the risk over your CWAs changed.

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

## Read-only API

Scripts and other systems can read **storm reports** (e.g. into a county EOC's dispatch system or a spreadsheet) and **nets with their rosters and logs** (e.g. for ARES reporting) over a read-only JSON/CSV API (FR-123, FR-124). It's **off** until an administrator turns it on in **Config → People → API**:
- **Who can use it**: off, administrators only, or people with the **Developer** role and administrators. Give the role in Config → Accounts → People and roles.
- **Limits**: requests a minute (default 60) and a day (default 5,000; 0 for none) per key; over that the answer is `429` with `Retry-After`. Refusals are counted on Config → Status like the site's other limits.
- **Keys per person** (default 5) and **the longest a key may last** (no limit by default).
- **Key in the address**: also accept `?key=…`, for tools that can't send headers (Google Sheets' IMPORTDATA). Off by default, since addresses end up in logs and browser history.

The page lists everyone's keys (name, the first characters, what it may read, made, last used, expires, whether it works now) and an administrator can revoke any of them.

People make their own keys from their menu → **API keys**: a name, what it may read (storm reports, nets) and when it expires. The key (`sss_…`) is shown **once**; only a hash is stored. A key reads **as its owner**: storm reports with contacts, dispositions and injuries / fatalities for people who can open the Report log (the same rules), what members see on the map for others; nets for any approved member. It stops working at once if the API is turned off or narrowed, the person loses the Developer role, is suspended or deactivated, or the key expires or is revoked. Nothing can be changed through it.

Requests send `Authorization: Bearer sss_…` to `/api/v1/` (the key's details), `/api/v1/reports` (also `.csv`, `.geojson`; `from`/`to` local dates, or `since` an ISO time for picking up new reports), `/api/v1/reports/<id>`, `/api/v1/nets` (`from`/`to`, or `status=open`), `/api/v1/nets/<id>` (shifts, roster, reports, log), `/api/v1/nets/<id>/roster.csv` and `/log.csv`. Times are in the key owner's time zone with the offset. The full documentation is on the public site at `/api/`.

## Database settings

The `db` service starts PostgreSQL with settings for a small host: 6 GB of memory and 6 cores for the whole stack, APRS monitor included. Each one can be changed in the env file (`PG_*` in `.env.example`) without touching the compose file:

| Setting | Default | Env | What it's for |
|---|---|---|---|
| `shared_buffers` | 512MB | `PG_SHARED_BUFFERS` | PostgreSQL's own cache. About a quarter of the stack's memory on a bigger host |
| `effective_cache_size` | 1536MB | `PG_EFFECTIVE_CACHE_SIZE` | How much the planner may assume is cached (it allocates nothing). About three quarters |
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

## Upgrading from PostgreSQL 18

The stack runs **PostgreSQL 19 with PostGIS 3.7** in its own database image, built from `docker/db` on `postgis/postgis:19-3.7`. Two things set it apart from the stock image:

- **The TIGER geocoder and address standardizer.** PostGIS 3.7 no longer bundles them; they're released separately now. The image adds them from the PostgreSQL apt repository. The geocoder is pinned to 2025.2, because its next release changes how its tables are laid out.
- **PostgreSQL 18 itself,** for the one-time move below.

CI builds the image and pushes it as `$CI_REGISTRY_IMAGE/db:19-3.7-<hash>`; `DB_IMAGE` in `.gitlab-ci.yml` names it. The hash covers `docker/db`, so a change there gets a new tag, and a test fails until `DB_IMAGE` names it. The `db-image` job also rebuilds the image when `postgis/postgis:19-3.7` moves on, for security fixes.

**Stacks on PostgreSQL 18 move by themselves.** The first time the new image starts on a volume with PostgreSQL 18 data and no PostgreSQL 19 data, it moves the data before starting. That happens however it's started: the CI deploy, Dockhand, or a plain `docker compose up`. The move:

1. starts the 18 server briefly, so a container that was stopped uncleanly recovers, and reads its settings (superuser, encoding, locale, checksums);
2. makes a matching 19 cluster and runs `pg_upgrade --check`, then `pg_upgrade`;
3. brings the extensions up to date in every database: PostGIS 3.6 → 3.7, the geocoder 3.6 → 2025.2, the address standardizer 3.6 → 3.7;
4. fills in any missing planner statistics, then starts PostgreSQL 19 as usual.

The database log shows each step and each database's extension versions. The deploy job starts `db` on its own first and gives it up to an hour. Its health check allows an hour of start-up too, so a long move isn't counted as a failure. Other services wait for the database to be healthy.

`PG_UPGRADE_MODE` in the env file chooses how the files are moved:

| Mode | Speed and room | The 18 data afterwards |
|---|---|---|
| `copy` (default) | Copies every file: needs room for a second copy, and takes about as long as copying it | Unchanged, so going back is deploying the previous release |
| `clone` | Copy-on-write, where the filesystem supports it (Btrfs, XFS with reflink): fast, little extra room | Unchanged |
| `link` | Hard links: minutes even for a large database, no extra room | Can't be used once 19 has started |

A stack with a lot of TIGER data loaded (several GB a state) may want `link`, after a backup.

**If the move fails,** the database doesn't start. The app never starts on an empty database, and the deploy job fails. The partly built 19 folder is removed and the 18 data isn't touched. A note, `.pg-upgrade-failed`, stops later starts from retrying until it's deleted. The database log has the reason, with the tail of `pg_upgrade`'s own logs. To try again once it's fixed:

```bash
docker run --rm -v <project>_pgsql:/v alpine rm /v/.pg-upgrade-failed
```

**To move it by hand instead,** set `PG_AUTO_UPGRADE=false`. The database then refuses to start on 18 data, and says so.

**Afterwards,** the 18 data stays in the volume's `18` folder. Once you're happy with the new database (or straight away in `link` mode), remove it:

```bash
docker run --rm -v <project>_pgsql:/v alpine rm -rf /v/18
```

**Stacks run outside CI** (Dockhand, Portainer, a manual `docker compose`) need the database image changed: set `DB_IMAGE`, or put the image on the `db` service. Choose one of these tags, like the app's:

| Tag | Moved by | Follows |
|---|---|---|
| `<registry>/<project>/db:dev` | each dev deploy, after tests | whatever dev runs, like the app's `:dev` |
| `<registry>/<project>/db:latest` | each release | the released image, like the app's `:latest` |
| `<registry>/<project>/db:19` (recommended) | each dev deploy and release, after tests | the newest tested build of PostgreSQL 19, with its fixes; a new major version is a deliberate switch to `db:20` |
| `<registry>/<project>/db:19-3.7-<hash>` (`DB_IMAGE` in `.gitlab-ci.yml`) | nothing | pinned |

With `db:dev` or `db:latest`, a future major version reaches the stack on its next pull and moves the data on that start. In `link` mode there's no going back from that without a backup.

**Keeping it patched:** CI rebuilds the image from scratch, so it gets current packages, when `postgis/postgis:19-3.7` moves on (PostgreSQL, PostGIS and Debian fixes), or once it's six days old (`REFRESH_DAYS`, for fixes to the packages it adds). Otherwise it's left alone. Checking costs only a manifest lookup, because the runner host keeps the images. Stacks on a moving tag pick up a rebuild on their next pull. The volume stays the same. Starting the stock `postgis/postgis:19-3.7` image on an 18 stack's volume would start an empty database beside the old one. It also lacks the TIGER geocoder.

**Local development:** `docker compose up --build` builds the image from `docker/db` and moves the local data the same way.

**APRS monitor on its own server:** set `DB_IMAGE` in its `.env` too. Its data moves on the next start.

**Backups:** take one with `pg_dump` before a production upgrade, as before any release.

## Upgrading from PostgreSQL 17

Stacks made before the move to PostgreSQL 18 ran PostgreSQL 17 with PostGIS 3.5. They move straight to the current database (PostgreSQL 19) by dump and restore, as below. A new major version can't open the old data files, and the PostgreSQL 18 and later images keep their data in a different place (a versioned folder under `/var/lib/postgresql`, volume `pgsql`). So the data is moved once, by dump and restore, into a new volume.

**Deployed stacks move by themselves.** The deploy job runs `docker/pg-upgrade.sh` before starting the app, and the script works like this:

1. If there's PostgreSQL 17 data that hasn't been moved yet, it stops the stack.
2. It starts the old data under PostgreSQL 17 (service `db-old`, which runs only for this).
3. It copies every database into the new server with that server's own `pg_dump` and `pg_restore`, stopping at the first error.
4. It compares row counts table by table and analyzes the new database.

The copy includes the APRS monitor's database. Its site keys and settings come across. The data in its unlogged tables (positions, counters) doesn't: it's rebuilt by listening.

On a typical dev database it takes well under a minute. Later deploys see the move is done and skip it. A new stack has nothing to move.

If anything fails, the deploy stops before the app starts. The half-filled new volume is removed, so the next deploy tries again from the start.

**The old data is kept.** The PostgreSQL 17 volume (`<project>_pgdata`) is never changed. To go back, deploy the previous release. Once you're happy with the new database, remove the old volume on the host, for example:

```bash
docker volume rm storm-spotter-suite-dev_pgdata
```

**Local development:** after pulling, run this once before `docker compose up`:

```bash
docker/pg-upgrade.sh -f docker-compose.yml
```

If you started the new database before moving, the script stops and changes nothing. In that case remove the new, empty `<project>_pgsql` volume and run the script again.

**A manual deploy** runs the same command with your project name and compose file before `up`:

```bash
APP_IMAGE=<image> docker/pg-upgrade.sh -p storm-spotter-suite -f docker-compose.deploy.yml
```

**APRS monitor on its own server:** run the script there with the monitor's old volume named:

```bash
OLD_VOLUME=aprsdata docker/pg-upgrade.sh -p aprs-monitor -f docker-compose.aprs.yml
```

Its site keys come across, so the app's `APRS_MONITOR_KEY` keeps working.

**Backups:** take one with `pg_dump` before a production upgrade, as before any release.

## Verifying the Install

```
curl http://localhost:8000/healthz      # {"status": "ok", "service": "public", "database": "ok", "redis": "ok", "partitions": "ok"}
curl http://127.0.0.1:8001/healthz      # same, with "service": "admin"
docker compose ps                       # web and admin show (healthy)
```

`/healthz` returns HTTP 503 with the failing check marked `"error"` if the database or Redis can't be reached, or this month's partitions are missing. On a new install, until first-time setup is finished, the public site's other pages answer 503 ("being set up") and the admin site's lead to the wizard; `/healthz` works throughout.

### Errors and warnings

**Config → Status → Errors & warnings** (a page of its own, next to *Overview*) lists the warnings and errors the web, admin, worker, beat and NWWS-OI services have logged, newest first, including Gunicorn's own messages such as a worker timing out or being killed, so you don't need shell access to the host to see what went wrong.
- **Live:** with *Live* ticked, it refreshes every 5 seconds. It pauses while you have a row open to read its traceback.
- **Events:** below the list, the Events list (ingest paused, streams re-baselined after downtime and so on), also refreshed live. It used to be on *Status → Overview*.
- **Filters:** errors only, or one service.
- **Repeats:** a message that repeats is counted on one row ("×12 since 14:02") rather than filling the list.
- **What's left out:** pages not found and other visitor mistakes (4xx). The APRS monitor runs without Redis, so its state shows under Feeds on *Status → Overview* instead.
- **Secrets are masked** before anything is stored: `DJANGO_SECRET_KEY`, the values of environment variables whose names contain KEY, SECRET, TOKEN or PASSWORD, passwords in URLs, Slack tokens and webhook paths, and `Authorization` headers. Messages can still contain things such as user names and addresses, so the list is admin-only.
- **Where it's kept:** in Redis, the newest `ERRORLOG_KEEP` rows (default 500). **Clear** empties it. Losing Redis only loses this list. The full output, including INFO lines, is still each container's own log (`docker compose logs -f worker`).

The page doesn't read the Docker socket, on purpose: even mounted read-only, the socket gives full control of the host.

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
