import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-not-secret")  # noqa: S105

from .public import *  # noqa: E402, F403

DEBUG = False
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CELERY_TASK_ALWAYS_EAGER = True
# Static files aren't collected in the test run; WhiteNoise isn't needed there.
MIDDLEWARE = [m for m in MIDDLEWARE if m != "whitenoise.middleware.WhiteNoiseMiddleware"]  # noqa: F405

# Ingest/relay: a fixed test-only key and a generic UA (no network is used in tests).
FIELD_ENCRYPTION_KEY = "yMk9tq6a4QpQ0m3hDqk0r8cE1o2Jx2c3q0x6aYp2r1Q="  # noqa: S105
NWS_USER_AGENT = "storm-spotter-suite-tests"
DEV_SEED_CWA = ""

# The APRS monitor (spotter.settings.aprs) has its own database in deployment; tests install
# its app here so both sides run against the one test database.
INSTALLED_APPS = [*INSTALLED_APPS, "apps.aprsmon"]  # noqa: F405

# Tests that need the Status error log switch it on and use an in-memory list.
ERRORLOG_ENABLED = False
# Site settings from the database (apps.core.conf) would override the test settings; the
# tests that need them turn it on.
CONF_FROM_DB = False
# Tests run as an installed site; the setup tests open it themselves.
SETUP_GATE = False
