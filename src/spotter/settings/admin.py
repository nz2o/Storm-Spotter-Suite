"""Admin control panel (FR-111): a separate service/port, meant to be bound to
localhost, an internal network, or a VPN rather than exposed publicly.

It uses its own session cookie, so signing in to the public app does not sign you
in here (see the admin-SSO open question in docs/requirements.md).
"""

from .base import *  # noqa: F403

SERVICE_ROLE = "admin"
ROOT_URLCONF = "spotter.urls_admin"
SESSION_COOKIE_NAME = "sss_admin_session"
CSRF_COOKIE_NAME = "sss_admin_csrftoken"
