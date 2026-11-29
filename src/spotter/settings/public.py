"""Public-facing map app (spotters, net control). No admin routes are mounted."""

from .base import *  # noqa: F403

SERVICE_ROLE = "public"
ROOT_URLCONF = "spotter.urls_public"
SESSION_COOKIE_NAME = "sss_session"
