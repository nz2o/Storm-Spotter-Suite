"""Settings shared by every service (public web, admin, worker, beat).

All deployment-specific values come from the environment (see .env.example).
Nothing secret is ever hardcoded here.
"""

import os
from pathlib import Path

from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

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


DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = env("DJANGO_SECRET_KEY", required=True)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Which service this process is ("public" or "admin"); set by the service settings module.
SERVICE_ROLE = "public"

# Public URL the app is reached at through the external reverse proxy, used for links in
# Slack posts. In Slack webhook mode, Slack also fetches map images from it, so it must be
# reachable from the internet; bot-token mode uploads images directly (FR-43).
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

# TLS terminates at the operator's external reverse proxy.
if env_bool("DJANGO_BEHIND_TLS_PROXY", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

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
    "django.contrib.gis",
    "django.contrib.postgres",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "apps.core",
    "apps.accounts",
    "apps.alerts",
    "apps.reports",
    "apps.slack",
    "apps.console",  # admin-service pages; its URLs are only mounted in urls_admin
]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Above Session/CSRF middleware so its response pass sees the cookies they set.
    "apps.core.middleware.LocalHttpCookieMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.core.context_processors.service",
            ],
        },
    },
]

WSGI_APPLICATION = "spotter.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": env("POSTGRES_DB", "spotter"),
        "USER": env("POSTGRES_USER", "spotter"),
        "PASSWORD": env("POSTGRES_PASSWORD", ""),
        "HOST": env("POSTGRES_HOST", "db"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }
}

# Custom user model from day one (FR-19/51); profile fields are added after DBA review.
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"  # operational times are UTC throughout (see UI Layout in requirements)
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = Path(env("DJANGO_STATIC_ROOT", "/app/staticfiles"))
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", "/app/media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REDIS_URL = env("REDIS_URL", "redis://redis:6379/0")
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
# Ingest schedules are added below, once their intervals are known.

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
SPC_OUTLOOK_POLL_SECONDS = int(env("SPC_OUTLOOK_POLL_SECONDS", "300"))
SPC_MD_POLL_SECONDS = int(env("SPC_MD_POLL_SECONDS", "120"))
# Radar under alert polygons on Slack maps (IEM NEXRAD tiles; NWS RIDGE2 has no storm-
# relative velocity product). RADAR_OPACITY 0-1.
RADAR_TILE_BASE = env(
    "RADAR_TILE_BASE", "https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0"
).rstrip("/")
RADAR_INFO_BASE = env("RADAR_INFO_BASE", "https://mesonet.agron.iastate.edu").rstrip("/")
RADAR_OPACITY = float(env("RADAR_OPACITY", "0.8"))
MAP_TILE_URL = env("MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
# Fernet key for secrets stored in the database (Slack bot token, webhook URLs).
FIELD_ENCRYPTION_KEY = env("FIELD_ENCRYPTION_KEY", "")
# Dev convenience: on deploy, add and select this office as primary if none is selected.
DEV_SEED_CWA = env("DEV_SEED_CWA", "").strip().upper()

CELERY_TASK_ROUTES = {
    "apps.alerts.tasks.*": {"queue": "ingest"},
    "apps.slack.tasks.*": {"queue": "relay"},
}
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_BEAT_SCHEDULE.update(
    {
        "ingest-alerts": {"task": "apps.alerts.tasks.ingest_alerts", "schedule": NWS_POLL_SECONDS},
        "expire-alerts": {"task": "apps.alerts.tasks.expire_alerts", "schedule": 60},
        "ingest-lsr": {"task": "apps.alerts.tasks.ingest_lsr", "schedule": LSR_POLL_SECONDS},
        "ingest-text-products": {
            "task": "apps.alerts.tasks.ingest_text_products",
            "schedule": TEXT_PRODUCT_POLL_SECONDS,
        },
        "ingest-spc-outlooks": {
            "task": "apps.alerts.tasks.ingest_spc_outlooks",
            "schedule": SPC_OUTLOOK_POLL_SECONDS,
        },
        "ingest-spc-mds": {
            "task": "apps.alerts.tasks.ingest_spc_mds",
            "schedule": SPC_MD_POLL_SECONDS,
        },
    }
)

# Monthly partitions kept created ahead of now, for the partitioned log tables.
PARTITION_MONTHS_AHEAD = int(env("PARTITION_MONTHS_AHEAD", "3"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}
