"""The APRS monitor service (FR-167, FR-168): its own small Django project in the same image.

Only the monitor's app is installed, with its own database (APRS_DB_*, falling back to
POSTGRES_*), so it shares nothing with the app's database and can run in the stack or on a
separate server. No sessions, users or templates: a JSON API authenticated by site keys.
"""

import os
import secrets
from pathlib import Path


def env(name, default=""):
    return os.environ.get(name, default)


BASE_DIR = Path(__file__).resolve().parent.parent.parent
# Nothing is signed or stored with it (no sessions, no CSRF); a fresh one per start is fine.
from spotter import keyfiles  # noqa: E402  (no Django imports)

SECRET_KEY = keyfiles.secret_key() or secrets.token_urlsafe(50)
DEBUG = False
ALLOWED_HOSTS = [h.strip() for h in env("APRS_ALLOWED_HOSTS", "*").split(",") if h.strip()]
SERVICE_ROLE = "aprs"

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.gis",
    # Its ArrayFields need it installed (a Django 6.1 system check).
    "django.contrib.postgres",
    "apps.aprsmon",
]
MIDDLEWARE = ["django.middleware.common.CommonMiddleware"]
ROOT_URLCONF = "spotter.urls_aprs"
WSGI_APPLICATION = "spotter.wsgi.application"
TEMPLATES = []

# Its own login if APRS_DB_USER is set (e.g. on a separate server); else the app's own
# login (sss_app) once the main stack's migrate has set it up, else POSTGRES_USER.
DB_OWNER_USER = env("POSTGRES_USER", "spotter")
_LOGIN = keyfiles.database_login(DB_OWNER_USER)
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": env("APRS_DB_NAME", "aprs"),
        "USER": env("APRS_DB_USER") or _LOGIN[0],
        "PASSWORD": env("APRS_DB_PASSWORD") or _LOGIN[1],
        "HOST": env("APRS_DB_HOST") or env("POSTGRES_HOST", "db"),
        "PORT": env("APRS_DB_PORT") or env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}
