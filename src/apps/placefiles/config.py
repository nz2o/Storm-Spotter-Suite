"""Placefile settings an administrator sets in Config → Placefiles (core_site_setting)."""

from apps.core.models import SiteSetting

KEY = "placefiles.settings"
DEFAULTS = {
    # Admin URL placefiles on private networks (e.g. a GRLevelX server on the LAN).
    "allow_private": False,
    # How many placefiles each user may upload for themselves.
    "user_max": 10,
}
USER_MAX_CHOICES = [0, 1, 3, 5, 10, 20, 50]


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    value["allow_private"] = bool(value["allow_private"])
    if value["user_max"] not in USER_MAX_CHOICES:
        value["user_max"] = DEFAULTS["user_max"]
    return value


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
