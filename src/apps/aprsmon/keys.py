"""Site keys for the APRS monitor (FR-168). No Django imports: the app's settings use it too.

In the stack, the app and the monitor share the env file, so they work out the same key
from DJANGO_SECRET_KEY: nothing to copy between them. `aprs-migrate` registers it as the
site "this-stack" on every deploy (so a new secret key just works), and the app uses it when
APRS_MONITOR_KEY isn't set. A monitor on another server uses keys from `aprs_add_site`.
"""

import hashlib
import hmac
import secrets

PREFIX = "aprs_"
LOCAL_SITE = "this-stack"
IN_STACK_URL = "http://aprs-api:8000"


def new_key():
    return PREFIX + secrets.token_urlsafe(32)


def hash_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


def local_key(secret_key):
    """The in-stack site's key, derived from DJANGO_SECRET_KEY (never the secret itself)."""
    digest = hmac.new(secret_key.encode(), b"storm-spotter-suite:aprs-monitor:this-stack",
                      hashlib.sha256).hexdigest()  # fmt: skip
    return PREFIX + digest


def in_stack(compose_profiles):
    return "aprs" in [p.strip() for p in (compose_profiles or "").split(",")]
