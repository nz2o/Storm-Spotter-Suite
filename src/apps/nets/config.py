"""Net settings an administrator sets in Config → Nets (stored in core_site_setting)."""

from apps.core.models import SiteSetting

KEY = "nets.settings"
START_RULES = {
    "warning": "Approved users, while a watch or warning is active (recommended)",
    "anyone": "Any approved user, any time",
    "role": "Only people with the Net control role",
}
POLL_SECONDS = (3, 5, 10, 15)
DEFAULTS = {"start_rule": "warning", "poll_seconds": 5, "recent_checkouts": 10}


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["start_rule"] not in START_RULES:
        value["start_rule"] = DEFAULTS["start_rule"]
    if value["poll_seconds"] not in POLL_SECONDS:
        value["poll_seconds"] = DEFAULTS["poll_seconds"]
    if not isinstance(value["recent_checkouts"], int) or not 0 <= value["recent_checkouts"] <= 50:
        value["recent_checkouts"] = DEFAULTS["recent_checkouts"]
    return value


def save(by, **values):
    current = get()
    current.update({k: v for k, v in values.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": current, "updated_by": by})
