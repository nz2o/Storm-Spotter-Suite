"""Placefile settings an administrator sets in Config → Polling → Placefiles (core_site_setting)."""

from apps.core.models import SiteSetting

KEY = "placefiles.settings"
DEFAULTS = {
    # Admin URL placefiles on private networks (e.g. a GRLevelX server on the LAN).
    "allow_private": False,
    # How many placefiles each user may upload for themselves.
    "user_max": 10,
    # Largest placefile accepted (fetched or uploaded), MB. Loops such as CIMSS ProbSevere
    # (30 two-minute frames) run past 2 MB.
    "max_mb": 10,
}
USER_MAX_CHOICES = [0, 1, 3, 5, 10, 20, 50]
MAX_MB_CHOICES = [2, 5, 10, 20, 50]


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    value["allow_private"] = bool(value["allow_private"])
    if value["user_max"] not in USER_MAX_CHOICES:
        value["user_max"] = DEFAULTS["user_max"]
    if value["max_mb"] not in MAX_MB_CHOICES:
        value["max_mb"] = DEFAULTS["max_mb"]
    return value


def max_bytes():
    return get()["max_mb"] * 1024 * 1024


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
