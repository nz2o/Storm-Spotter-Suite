"""Display settings kept with the account (FR-84).

Pages keep their settings under a name ("sss.map.prefs", ...) and read and write them
through static/js/prefs.js, which keeps a copy in the browser for speed and sends changes
here. Only the names in KEYS are accepted, each at most MAX_BYTES of JSON.
"""

import json

from django.db import transaction
from django.utils import timezone

from .models import UserPreferences

KEYS = {
    "sss.map.prefs": "Home map: layers, theme, radar, legend",
    "sss.netmap": "Net control map: layers, theme, radar, legend",
    "sss.reports.filter": "Recent reports filter",
    "sss.panes.home": "Home page panel sizes",
    "sss.panes.net": "Net control panel sizes",
}
MAX_BYTES = 8 * 1024


class PrefError(ValueError):
    pass


def for_user(user):
    """What a page needs: {"sync": bool, "reset": iso or "", "data": {...}}. ``reset``
    tells each browser to drop its own copies once after a reset, so they don't fill the
    account back up."""
    row = UserPreferences.objects.filter(user=user).first()
    if row is None:
        return {"sync": True, "reset": "", "data": {}}
    data = {k: v for k, v in row.data.items() if k in KEYS} if row.sync else {}
    reset = row.reset_at.isoformat() if row.reset_at else ""
    return {"sync": row.sync, "reset": reset, "data": data}


def _check(key, value):
    if key not in KEYS:
        raise PrefError("Unknown setting.")
    if value is not None and len(json.dumps(value)) > MAX_BYTES:
        raise PrefError("Setting too large.")


@transaction.atomic
def save(user, changes):
    """Merge {key: value} into the account's settings; a value of None removes that key.
    Ignored (returns False) while the person has sync off."""
    for key, value in changes.items():
        _check(key, value)
    row, _ = UserPreferences.objects.select_for_update().get_or_create(user=user)
    if not row.sync:
        return False
    data = dict(row.data)
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    row.data = data
    row.save(update_fields=["data", "updated_at"])
    return True


@transaction.atomic
def reset(user):
    """Back to the defaults everywhere: forget every saved setting (sync stays as set)."""
    row, _ = UserPreferences.objects.select_for_update().get_or_create(user=user)
    row.data = {}
    row.reset_at = timezone.now()
    row.save(update_fields=["data", "reset_at", "updated_at"])


@transaction.atomic
def set_sync(user, on):
    """Keep settings with the account, or on each device only (which forgets the copy
    held with the account)."""
    row, _ = UserPreferences.objects.select_for_update().get_or_create(user=user)
    row.sync = bool(on)
    if not row.sync:
        row.data = {}
    row.save(update_fields=["sync", "data", "updated_at"])
