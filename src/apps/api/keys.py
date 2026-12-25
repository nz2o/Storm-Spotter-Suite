"""Making, checking and revoking API keys (FR-123, FR-124).

A key belongs to one person and reads as them: it sees what they'd see in the app, and
stops working when they can't use the API any more (Config → API off, or admins only and
they aren't one, or they lost the Developer role), are suspended, deactivated or removed,
or the key expires or is revoked. Keys only read; nothing here changes anything else.

Keys look like ``sss_`` + 43 random characters; only their sha256 is stored.
"""

import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from apps.accounts.roles import in_role

from . import config
from .models import SCOPES, ApiKey

PREFIX = "sss_"
SHOWN = 12  # characters of the key kept to tell keys apart ("sss_AbCdEfGh")
TOUCH_EVERY = timedelta(minutes=1)


class ApiKeyProblem(Exception):
    """A key couldn't be made, or a request's key isn't good (status: the HTTP status for
    an API call: 401 no good key, 403 a good key that can't read this)."""

    def __init__(self, message, status=401):
        super().__init__(message)
        self.status = status


def hash_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


def is_admin(user):
    return bool(user.is_superuser or in_role(user, "administrator"))


def is_developer(user):
    from apps.accounts.approval import DEVELOPER_ROLE

    return in_role(user, DEVELOPER_ROLE)


def may_use(user, cfg=None):
    """Whether this person may hold and use keys now."""
    cfg = cfg or config.get()
    if cfg["mode"] == "off" or user is None or not user.is_active:
        return False
    if not getattr(user, "is_approved", False):
        return False
    if is_admin(user):
        return True
    return cfg["mode"] == "developers" and is_developer(user)


def why_not(user, cfg=None):
    """Why this person can't make keys ("" if they can)."""
    cfg = cfg or config.get()
    if cfg["mode"] == "off":
        return "The API is turned off on this site."
    if may_use(user, cfg):
        return ""
    if cfg["mode"] == "admins":
        return "On this site, only administrators can use the API."
    return "Using the API needs the Developer role; ask an administrator."


def active(user):
    now = timezone.now()
    return ApiKey.objects.filter(user=user, revoked_at__isnull=True).exclude(expires_at__lte=now)


def create(user, name, scopes, days=0):
    """Make a key; returns (ApiKey, the key itself: shown once, never stored)."""
    cfg = config.get()
    problem = why_not(user, cfg)
    if problem:
        raise ApiKeyProblem(problem)
    name = " ".join((name or "").split())[:80]
    if not name:
        raise ApiKeyProblem("Give the key a name, e.g. what will use it.")
    scopes = sorted({s for s in scopes if s in SCOPES})
    if not scopes:
        raise ApiKeyProblem("Choose what the key may read.")
    if days not in dict(config.expiry_choices(cfg)):
        raise ApiKeyProblem("Choose when the key expires.")
    if active(user).count() >= cfg["max_keys"]:
        raise ApiKeyProblem(f"You already have {cfg['max_keys']} keys; revoke one first.")
    key = PREFIX + secrets.token_urlsafe(32)
    row = ApiKey.objects.create(
        user=user,
        name=name,
        prefix=key[:SHOWN],
        key_hash=hash_key(key),
        scopes=scopes,
        expires_at=timezone.now() + timedelta(days=days) if days else None,
    )
    return row, key


def revoke(key, by):
    if key.revoked_at is None:
        key.revoked_at, key.revoked_by = timezone.now(), by
        key.save(update_fields=["revoked_at", "revoked_by"])


def check(key_text, scope):
    """The ApiKey for a request's key, or ApiKeyProblem saying why not (shown to the caller)."""
    if not key_text or not key_text.startswith(PREFIX):
        raise ApiKeyProblem("Send your API key: Authorization: Bearer sss_…")
    key = ApiKey.objects.select_related("user").filter(key_hash=hash_key(key_text)).first()
    now = timezone.now()
    if key is None or key.revoked_at is not None:
        raise ApiKeyProblem("This API key isn't valid (unknown or revoked).")
    if key.expires_at is not None and key.expires_at <= now:
        raise ApiKeyProblem("This API key has expired.")
    if not may_use(key.user):
        raise ApiKeyProblem("This API key's account can't use the API now.", 403)
    if scope and scope not in key.scopes:
        raise ApiKeyProblem(f"This API key can't read {SCOPES[scope].lower()}.", 403)
    if key.last_used_at is None or now - key.last_used_at >= TOUCH_EVERY:
        ApiKey.objects.filter(pk=key.pk).update(last_used_at=now)
    return key
