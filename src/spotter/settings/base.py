"""Settings shared by every service (public web, admin, worker, beat).

All deployment-specific values come from the environment (see .env.example).
Nothing secret is ever hardcoded here.
"""

import os
import tempfile
from pathlib import Path

from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # src/


def env(name, default=None, *, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise ImproperlyConfigured(f"Environment variable {name} is required")
    return value


def env_bool(name, default=False):
    return str(os.environ.get(name, default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


from spotter import keyfiles  # noqa: E402  (no Django imports)

DEBUG = env_bool("DJANGO_DEBUG", False)
# The env file's, else the one the `keys` service generated (spotter.keyfiles).
SECRET_KEY = keyfiles.secret_key()
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "No secret key: set DJANGO_SECRET_KEY, or start the stack's `keys` service once "
        "(it generates one in the sss-keys volume)."
    )
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Which service this process is ("public" or "admin"); set by the service settings module.
SERVICE_ROLE = "public"

# Public URL the app is reached at through the external reverse proxy, used for links in
# Slack posts. In Slack webhook mode, Slack also fetches map images from it, so it must be
# reachable from the internet; bot-token mode uploads images directly (FR-43).
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

# TLS terminates at the operator's external reverse proxy.
BEHIND_TLS_PROXY = env_bool("DJANGO_BEHIND_TLS_PROXY", False)
# How many proxies of yours add to X-Forwarded-For; the client is the entry that many from
# the end. Without it, every visitor looks like the proxy, so allauth's per-address limits
# (failed sign-ins, sign-ups, password resets) would be shared by everyone: a few wrong
# passwords would lock the whole site out. Default: 1 behind the TLS proxy, else 0 (the
# header is ignored). Keep the app's port off the internet, or the header can be forged.
TRUSTED_PROXY_COUNT = int(env("DJANGO_TRUSTED_PROXY_COUNT", "1" if BEHIND_TLS_PROXY else "0"))
ALLAUTH_TRUSTED_PROXY_COUNT = TRUSTED_PROXY_COUNT
# HSTS: browsers that have seen it use HTTPS only, for this long. Hard to take back (they
# remember), so off unless set; your reverse proxy may send it already.
SECURE_HSTS_SECONDS = int(env("DJANGO_HSTS_SECONDS", "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("DJANGO_HSTS_INCLUDE_SUBDOMAINS", False)

# Content-Security-Policy: which scripts a page may run. "report" (default) only reports
# what it would block, to Config -> Status -> Errors & warnings (via /csp-report/); "enforce"
# blocks it; "off" sends nothing. Scripts: our own files and inline blocks carrying the
# request's nonce. Images from any https host (map tiles, radar). Styles may be inline.
CSP_MODE = env("DJANGO_CSP", "report").strip().lower()
_CSP_POLICY = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, CSP.NONCE, CSP.REPORT_SAMPLE],
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
    "img-src": [CSP.SELF, "data:", "blob:", "https:"],
    "font-src": [CSP.SELF, "data:"],
    "connect-src": [CSP.SELF],
    "worker-src": [CSP.SELF],
    "manifest-src": [CSP.SELF],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
    "report-uri": ["/csp-report/"],
}
CSP_POLICY = _CSP_POLICY  # apps.core.conf applies CSP_MODE changes from Config
SECURE_CSP = _CSP_POLICY if CSP_MODE == "enforce" else {}
SECURE_CSP_REPORT_ONLY = _CSP_POLICY if CSP_MODE == "report" else {}

if BEHIND_TLS_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    ACCOUNT_DEFAULT_HTTP_PROTOCOL = "https"

# Optionally let plain-HTTP requests from local networks keep working (cookies without the
# Secure flag) while proxied HTTPS traffic stays HTTPS-only. Off by default; see
# apps.core.middleware.LocalHttpCookieMiddleware.
ALLOW_HTTP_FROM_LOCAL = env_bool("DJANGO_ALLOW_HTTP_FROM_LOCAL", False)
LOCAL_NETWORKS = env_list(
    "DJANGO_LOCAL_NETWORKS",
    "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128,fc00::/7",
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # allauth's passkey list template loads it ({% load humanize %}).
    "django.contrib.humanize",
    "django.contrib.gis",
    "django.contrib.postgres",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "apps.accounts.apps.AllauthSlackProviderConfig",  # allauth Slack provider (relabelled)
    "allauth.socialaccount.providers.google",
    "allauth.socialaccount.providers.microsoft",
    "allauth.mfa",
    "apps.core",
    "apps.accounts",
    "apps.alerts",
    "apps.reports",
    "apps.nets",
    "apps.placefiles",
    "apps.stats",
    "apps.aprs",  # the app side of APRS; the monitor itself is apps.aprsmon
    "apps.uls",  # FCC ULS amateur licenses, their geocoding and the operators map layer
    "apps.whereabouts",  # people positions: best-known position per person (no tables)
    "apps.slack",
    "apps.api",  # the read-only API and API keys (FR-123, FR-124)
    "apps.console",  # admin-service pages; its URLs are only mounted in urls_admin
]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
    # Administrators (the role) get every model permission, like superusers.
    "apps.accounts.backends.AdministratorRoleBackend",
]

MIDDLEWARE = [
    # HEAD answered with no body (gunicorn warned on each one); outermost, see the class.
    "apps.core.middleware.HeadWithoutBodyMiddleware",
    # Settings and roles asked for many times in one request are read once (request_memo).
    "apps.core.request_memo.RequestMemoMiddleware",
    # Config → Site settings changes from any process (apps.core.conf), before anything
    # that reads them.
    "apps.core.middleware.SiteSettingsMiddleware",
    "apps.core.middleware.LiveSecurityMiddleware",
    # Content-Security-Policy header (SECURE_CSP / SECURE_CSP_REPORT_ONLY below).
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Above Session/CSRF middleware so its response pass sees the cookies they set.
    "apps.core.middleware.LocalHttpCookieMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "apps.core.middleware.LiveCsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # First-time setup: the admin site goes to the wizard, the public site waits.
    "apps.core.middleware.SetupGateMiddleware",
    # Times shown in the profile's time zone, else UTC.
    "apps.core.middleware.UserTimeZoneMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "apps.core.middleware.SetupReturnMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    # FR-103: signed-in users who never agreed to the policies are sent to agree once.
    "apps.accounts.middleware.PolicyGateMiddleware",
    # FR-64: last seen, written at most every few minutes per user.
    "apps.accounts.middleware.LastSeenMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "builtins": [
                "apps.core.templatetags.sss_time",
                "apps.uls.templatetags.callsign_tags",
            ],
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csp",  # {{ csp_nonce }}
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.core.context_processors.service",
                "apps.core.context_processors.pending_accounts",
                "apps.core.context_processors.active_net",
                "apps.core.context_processors.user_prefs",
                "apps.core.context_processors.distress",
            ],
        },
    },
]

WSGI_APPLICATION = "spotter.wsgi.application"

# The database login: the app's own (sss_app: owns the app's tables, not a superuser) once
# the migrate service has set it up (apps.core.dbroles), else POSTGRES_USER, the database's
# superuser. Steps that need the superuser run with SSS_DB_LOGIN=owner (docker/entrypoint.sh).
DB_OWNER_USER = env("POSTGRES_USER", "spotter")
_DB_USER, _DB_PASSWORD = keyfiles.database_login(DB_OWNER_USER)
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": env("POSTGRES_DB", "spotter"),
        "USER": _DB_USER,
        "PASSWORD": _DB_PASSWORD,  # env file, else generated
        "HOST": env("POSTGRES_HOST", "db"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }
}

# Custom user model from day one (FR-19/51).
AUTH_USER_MODEL = "accounts.User"

# --- Sign-in (django-allauth) ------------------------------------------------------------
# Methods offered side by side: Slack, Google, Microsoft, email + password, passkeys.
# Provider credentials and on/off switches live in Config -> Sign-in (encrypted in
# core_site_setting), not here; see apps.accounts.adapters / apps.accounts.signin.
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "/"
ACCOUNT_LOGOUT_REDIRECT_URL = "/"
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
SOCIALACCOUNT_ADAPTER = "apps.accounts.adapters.SocialAccountAdapter"
# Username too, so the bootstrap admin (which may have no email) can still sign in.
ACCOUNT_LOGIN_METHODS = {"email", "username"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
# Name, callsign, 13+ attestation and policy agreements (FR-101/103), on both the email
# signup form and the "finish signing up" form after a first social sign-in.
ACCOUNT_SIGNUP_FORM_CLASS = "apps.accounts.forms.SignupExtraForm"
ACCOUNT_FORMS = {"login": "apps.accounts.login_form.LoginForm"}
# Verification is offered but never blocks sign-in (email may not be configured yet).
ACCOUNT_EMAIL_VERIFICATION = "optional"
ACCOUNT_EMAIL_SUBJECT_PREFIX = "[Storm Spotter Suite] "
ACCOUNT_LOGIN_BY_CODE_ENABLED = False  # no magic links / emailed sign-in codes
SOCIALACCOUNT_AUTO_SIGNUP = False  # always show the signup form (age + policies)
SOCIALACCOUNT_LOGIN_ON_GET = False
SOCIALACCOUNT_STORE_TOKENS = False
# A Slack/Google/Microsoft sign-in whose email the PROVIDER has verified signs in to the
# existing account with that email and links it (how people get into an account an
# administrator created for them). allauth wipes any password on a match whose email we
# never verified, so a squatted signup can't be taken over.
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_PROVIDERS = {
    "google": {"SCOPE": ["profile", "email"]},
    "microsoft": {"SCOPE": ["User.Read"]},
}
# Optional for everyone: authenticator app, recovery codes, passkeys (also as sign-in).
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes", "webauthn"]
MFA_PASSKEY_LOGIN_ENABLED = True
MFA_TOTP_ISSUER = "Storm Spotter Suite"
MFA_ADAPTER = "apps.accounts.adapters.MFAAdapter"
# Passkeys belong to one domain. By default that's the host they were created on, so a
# passkey made on the public site doesn't work on the admin host. Set a parent domain both
# share (e.g. example.org for spotter.example.org + spotter-admin.example.org) to use one
# passkey on both. Changing it later invalidates existing passkeys.
WEBAUTHN_RP_ID = env("WEBAUTHN_RP_ID", "").strip().lower()

# Admin service URL: the main site's "Admin panel" link for administrators, links in
# Slack notices, and the sign-in callback URLs to register with Slack/Google/Microsoft
# (Config -> Sign-in, which falls back to the URL the page is viewed at).
ADMIN_BASE_URL = env("ADMIN_BASE_URL", "").rstrip("/")

# Policy documents users agree to (FR-103); synced into accounts_policy_document on deploy.
POLICY_DIR = Path(env("POLICY_DIR", str(BASE_DIR.parent / "docs")))

# Email (verification, password reset). Without EMAIL_HOST, mail is only logged.
# Django 6.1's MAILERS replaces the separate EMAIL_* settings; the env names stay the same.
_EMAIL_HOST = env("EMAIL_HOST", "")
EMAIL_CONFIGURED = bool(_EMAIL_HOST)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "") or "storm-spotter-suite@localhost"
MAILERS = {
    "default": (
        {
            "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "OPTIONS": {
                "host": _EMAIL_HOST,
                "port": int(env("EMAIL_PORT", "587")),
                "username": env("EMAIL_HOST_USER", ""),
                "password": env("EMAIL_HOST_PASSWORD", ""),
                "use_tls": env_bool("EMAIL_USE_TLS", True),
                "use_ssl": env_bool("EMAIL_USE_SSL", False),
                # Without one, a mail server that stops answering holds the request forever.
                "timeout": int(env("EMAIL_TIMEOUT", "30")),
            },
        }
        if EMAIL_CONFIGURED
        else {"BACKEND": "django.core.mail.backends.console.EmailBackend"}
    )
}
# allauth only lets people turn on 2FA/passkeys after verifying their email. Without
# outgoing mail nobody could verify, so 2FA would be unusable for email+password accounts:
# require verification only once email is configured.
MFA_ALLOW_UNVERIFIED_EMAIL = not EMAIL_CONFIGURED

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"  # stored and processed in UTC; pages show local time (UserTimeZoneMiddleware)
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = Path(env("DJANGO_STATIC_ROOT", "/app/staticfiles"))
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
# The web app manifest (the favicon's home-screen icons) with its proper type.
WHITENOISE_MIMETYPES = {".webmanifest": "application/manifest+json"}
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", "/app/media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The stack's own Redis gets the generated password added (spotter.keyfiles).
REDIS_URL = keyfiles.redis_url(env("REDIS_URL", "redis://redis:6379/0"))
# Django's cache (sign-in rate limits, cooldowns, short-lived results) in the same Redis, so
# every process shares it: web workers, the admin service and Celery. Without this each
# process kept its own copy, so a worker's result or the admin's "clear" never reached the
# web workers, and per-person limits counted once per worker. Redis down: see the backend.
CACHES = {
    "default": {
        "BACKEND": "apps.core.cache_backend.TolerantRedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": "sss:dj",
        "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2},
    }
}
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = None
CELERY_TIMEZONE = "UTC"
CELERY_TASK_IGNORE_RESULT = True
CELERY_BEAT_SCHEDULE = {
    # Keep monthly partitions created ahead for the partitioned log tables.
    "ensure-partitions": {
        "task": "apps.core.tasks.ensure_partitions",
        "schedule": crontab(hour=3, minute=17),
    },
    # Archive/drop old months per core_retention_policy (admin-editable).
    "apply-retention": {
        "task": "apps.core.tasks.apply_retention",
        "schedule": crontab(hour=3, minute=47),
    },
}

# --- NWS ingest and Slack relay ------------------------------------------------------
# api.weather.gov requires a User-Agent identifying the app and a contact for its operator,
# e.g. "storm-spotter-suite (you@example.org)". Ingest is paused while this is unset.
NWS_USER_AGENT = env("NWS_USER_AGENT", "").strip()
NWS_API_BASE = env("NWS_API_BASE", "https://api.weather.gov").rstrip("/")
NWS_POLL_SECONDS = int(env("NWS_POLL_SECONDS", "30"))
LSR_POLL_SECONDS = int(env("LSR_POLL_SECONDS", "120"))
# HWO / FTM / PNS text products (HWO_POLL_SECONDS is the old name, still honoured).
TEXT_PRODUCT_POLL_SECONDS = int(env("TEXT_PRODUCT_POLL_SECONDS", env("HWO_POLL_SECONDS", "900")))
# If the last successful alert poll is older than this, enabled streams are re-baselined
# before processing (changes from the outage are not auto-posted; see the status page).
RELAY_DOWNTIME_MINUTES = int(env("RELAY_DOWNTIME_MINUTES", "15"))
SPC_BASE_URL = env("SPC_BASE_URL", "https://www.spc.noaa.gov").rstrip("/")
# weather.gov itself: the Graphical Hazardous Weather Outlook data (/source/<office>/ghwo/).
NWS_WEB_BASE = env("NWS_WEB_BASE", "https://www.weather.gov").rstrip("/")
# Surface observations (FR-58): IEM's current conditions (one request per state), the
# preferred source; api.weather.gov's stations are the fallback (Config -> Map).
IEM_API_BASE = env("IEM_API_BASE", "https://mesonet.agron.iastate.edu").rstrip("/")
# River gauges (FR-59): NOAA's National Water Prediction Service API and website.
NWPS_API_BASE = env("NWPS_API_BASE", "https://api.water.noaa.gov/nwps/v1").rstrip("/")
NWPS_WEB_BASE = env("NWPS_WEB_BASE", "https://water.noaa.gov").rstrip("/")
SPC_OUTLOOK_POLL_SECONDS = int(env("SPC_OUTLOOK_POLL_SECONDS", "120"))
SPC_MD_POLL_SECONDS = int(env("SPC_MD_POLL_SECONDS", "120"))
# Radar under alert polygons on Slack maps (IEM NEXRAD tiles; NWS RIDGE2 has no storm-
# relative velocity product). RADAR_OPACITY 0-1.
RADAR_TILE_BASE = env(
    "RADAR_TILE_BASE", "https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0"
).rstrip("/")
RADAR_INFO_BASE = env("RADAR_INFO_BASE", "https://mesonet.agron.iastate.edu").rstrip("/")
RADAR_OPACITY = float(env("RADAR_OPACITY", "0.8"))
# NWS GeoServer (WMS): the radar fallback when IEM isn't current (MRMS mosaic, each
# radar's super-res reflectivity and base velocity).
RADAR_NOAA_WMS_BASE = env("RADAR_NOAA_WMS_BASE", "https://opengeo.ncep.noaa.gov/geoserver").rstrip(
    "/"
)
# NOAA Level II on AWS: real-time chunks, and complete volume files (the live map's first
# choice for single-site radar).
LEVEL2_CHUNKS_BASE = env(
    "LEVEL2_CHUNKS_BASE", "https://unidata-nexrad-level2-chunks.s3.amazonaws.com"
).rstrip("/")
LEVEL2_ARCHIVE_BASE = env(
    "LEVEL2_ARCHIVE_BASE", "https://unidata-nexrad-level2.s3.amazonaws.com"
).rstrip("/")
# Public NOAA Level III archive (correlation coefficient for the live map is drawn from it).
LEVEL3_ARCHIVE_BASE = env(
    "LEVEL3_ARCHIVE_BASE", "https://unidata-nexrad-level3.s3.amazonaws.com"
).rstrip("/")
# Geocoders for typed report locations (Config → Reports picks which and in what order).
GEOCODER_CENSUS_URL = env("GEOCODER_CENSUS_URL", "https://geocoding.geo.census.gov").rstrip("/")
GEOCODER_NOMINATIM_URL = env(
    "GEOCODER_NOMINATIM_URL", "https://nominatim.openstreetmap.org"
).rstrip("/")
# Geocodio, for administrators' manual lookups on Address problems (the key is set in Config).
GEOCODER_GEOCODIO_URL = env("GEOCODER_GEOCODIO_URL", "https://api.geocod.io/v2.2").rstrip("/")
GEOCODER_GEOAPIFY_URL = env("GEOCODER_GEOAPIFY_URL", "https://api.geoapify.com/v1").rstrip("/")
# Photon (OpenStreetMap, no key), also for manual lookups; komoot's public server by default.
GEOCODER_PHOTON_URL = env("GEOCODER_PHOTON_URL", "https://photon.komoot.io").rstrip("/")
MAP_TILE_URL = env("MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
# Credit line shown on the interactive maps; match it to MAP_TILE_URL's provider.
MAP_TILE_ATTRIBUTION = env("MAP_TILE_ATTRIBUTION", "") or "© OpenStreetMap contributors"
# Optional dark base map for the live map's dark mode (e.g. a CARTO "dark_all" URL, if your
# use fits their terms). Empty: dark mode darkens MAP_TILE_URL's tiles in the browser.
MAP_TILE_URL_DARK = env("MAP_TILE_URL_DARK", "")
MAP_TILE_ATTRIBUTION_DARK = env("MAP_TILE_ATTRIBUTION_DARK", "")
# Fernet key for secrets stored in the database (Slack bot token, webhook URLs).
FIELD_ENCRYPTION_KEY = keyfiles.field_encryption_key()  # env file, else generated
# Dev convenience: on deploy, add and select this office as primary if none is selected.
DEV_SEED_CWA = env("DEV_SEED_CWA", "").strip().upper()

CELERY_TASK_ROUTES = {
    "apps.alerts.tasks.*": {"queue": "ingest"},
    "apps.slack.tasks.*": {"queue": "relay"},
}
CELERY_TASK_DEFAULT_QUEUE = "default"
# Ingest feeds are started by one dispatcher, so their intervals can be changed in
# Config -> Polling without a redeploy (the *_POLL_SECONDS values above are the defaults).
CELERY_BEAT_SCHEDULE.update(
    {
        "dispatch-polls": {"task": "apps.core.tasks.dispatch_polls", "schedule": 5},
        # Scheduled nets: open on standby at the start time, Slack reminders.
        "net-schedules": {"task": "apps.nets.tasks.run_schedules", "schedule": 60},
        # Members inside an alert of a type they chose (Tornado Warning unless they change
        # it) get a Slack direct message, once per alert.
        "alert-dms": {"task": "apps.whereabouts.tasks.alert_dms", "schedule": 30},
        # Suspensions that have run out (FR-109): the account comes back within a minute.
        # Location history past each person's limit (5 days to the site's, default 30).
        # Map images published for Slack by URL (webhook posts, alert cards): 60 days.
        "purge-relay-maps": {
            "task": "apps.slack.tasks.purge_relay_maps",
            "schedule": crontab(hour=4, minute=17),
        },
        "purge-location-history": {
            "task": "apps.accounts.tasks.purge_location_history",
            "schedule": crontab(hour=4, minute=7),
        },
        # APRS messages past Config -> APRS -> Message retention (FR-175 to FR-177).
        "purge-aprs-messages": {
            "task": "apps.aprs.tasks.purge_messages",
            "schedule": crontab(hour=4, minute=17),
        },
        # FCC ULS (FR-24 to FR-26): does nothing until turned on in Config → Map → FCC ULS
        # Data; then the full file weekly, daily changes and geocoding.
        "uls-tick": {"task": "apps.uls.tasks.tick", "schedule": crontab(minute=23)},
        # Census data: loads the ZIP code centres if they're missing (they're the fallback
        # location for reports, people and FCC licenses).
        "census-check": {"task": "apps.core.tasks.census_check", "schedule": crontab(minute=11)},
        "lift-expired-suspensions": {
            "task": "apps.accounts.tasks.lift_expired_suspensions",
            "schedule": 60,
        },
    }
)

# US ZIP code centres (FR-86): the Census Bureau's ZCTA Gazetteer file.
ZIP_CENTROIDS_URL = env(
    "ZIP_CENTROIDS_URL",
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/"
    "2024_Gaz_zcta_national.zip",
)

# FCC ULS public access files (FR-24): complete/l_amat.zip and daily/l_am_<day>.zip.
ULS_BASE_URL = env("ULS_BASE_URL", "https://data.fcc.gov/download/pub/uls").rstrip("/")
# County and ZIP code boundaries for the operators layer's shaded areas (Census Bureau
# generalized files; ZIP code areas are published for census years only).
ULS_COUNTY_URL = env(
    "ULS_COUNTY_URL",
    "https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_county_500k.zip",
)
ULS_ZCTA_URL = env(
    "ULS_ZCTA_URL",
    "https://www2.census.gov/geo/tiger/GENZ2020/shp/cb_2020_us_zcta520_500k.zip",
)

# Local TIGER geocoder (optional component, owner request 2026-12-18): installed when
# COMPOSE_PROFILES includes "tiger" (or TIGER_ENABLED=1). Its data lives in its own database
# (TIGER_DB_NAME) on the stack's Postgres server, loaded from Config → FCC ULS Data; while
# downloading, each state's files are kept under TIGER_STAGING and removed once loaded.
TIGER_ENABLED = env_bool("TIGER_ENABLED") or "tiger" in [
    p.strip() for p in env("COMPOSE_PROFILES", "").split(",")
]
TIGER_DB_NAME = env("TIGER_DB_NAME", "tiger")
TIGER_STAGING = env("TIGER_STAGING", os.path.join(tempfile.gettempdir(), "tiger"))

# APRS (FR-9, FR-167-173): the APRS monitor service this site uses, in the stack
# (http://aprs-api:8000) or on its own server, and this site's key from `aprs_add_site`.
# In the stack (COMPOSE_PROFILES includes "aprs") both default: the in-stack URL, and a key
# both sides derive from DJANGO_SECRET_KEY (apps.aprsmon.keys). Set them for a monitor on
# another server.
from apps.aprsmon import keys as _aprs_keys  # noqa: E402  (no Django imports)

_APRS_IN_STACK = _aprs_keys.in_stack(env("COMPOSE_PROFILES", ""))
APRS_MONITOR_URL = (
    env("APRS_MONITOR_URL", "") or (_aprs_keys.IN_STACK_URL if _APRS_IN_STACK else "")
).rstrip("/")
APRS_MONITOR_KEY = env("APRS_MONITOR_KEY", "") or (
    _aprs_keys.local_key(SECRET_KEY) if _APRS_IN_STACK else ""
)

# Monthly partitions kept created ahead of now, for the partitioned log tables.
PARTITION_MONTHS_AHEAD = int(env("PARTITION_MONTHS_AHEAD", "3"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
        # Warnings and errors, secrets masked, for Config → Status → Errors & warnings.
        "errorlog": {"class": "apps.core.errorlog.RedisHandler", "level": "WARNING"},
    },
    "root": {"handlers": ["console", "errorlog"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        # Requests for a host name the site doesn't serve (scanners trying the bare IP): to
        # the container log only, not Status's errors, as Django's docs suggest.
        "django.security.DisallowedHost": {"handlers": ["console"], "propagate": False},
    },
}
# How many recent warnings and errors the Status page keeps (repeats are counted, not kept).
ERRORLOG_KEEP = int(env("ERRORLOG_KEEP", "500"))
ERRORLOG_ENABLED = True
