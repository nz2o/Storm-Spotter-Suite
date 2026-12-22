"""Config → API (FR-123): who may use the read-only API and how much. Stored in
core_site_setting "api.settings"."""

from apps.core.models import SiteSetting

KEY = "api.settings"
MODES = {
    "off": "Off: no keys work and no one can make them",
    "admins": "Administrators only",
    "developers": "People with the Developer role, and administrators",
}
PER_MINUTE = (1, 600)
PER_DAY = (0, 1_000_000)  # 0: no daily limit
MAX_KEYS = (1, 20)
EXPIRY_DAYS = (0, 30, 90, 365)  # choices when making a key; 0: never
DEFAULTS = {
    "mode": "off",
    "per_minute": 60,
    "per_day": 5000,
    # The key in the address (?key=…) as well as the Authorization header, for tools that
    # can't send headers (Google Sheets' IMPORTDATA). Off by default: addresses end up in
    # logs and browser history.
    "key_in_url": False,
    "max_keys": 5,
    # The longest a key may last (days; 0: no limit).
    "max_days": 0,
}


def _clamp(value, bounds, default):
    try:
        return max(bounds[0], min(int(value), bounds[1]))
    except (TypeError, ValueError):
        return default


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    saved = row.value if row and isinstance(row.value, dict) else {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in saved.items() if k in DEFAULTS})
    if out["mode"] not in MODES:
        out["mode"] = DEFAULTS["mode"]
    out["per_minute"] = _clamp(out["per_minute"], PER_MINUTE, DEFAULTS["per_minute"])
    out["per_day"] = _clamp(out["per_day"], PER_DAY, DEFAULTS["per_day"])
    out["max_keys"] = _clamp(out["max_keys"], MAX_KEYS, DEFAULTS["max_keys"])
    out["max_days"] = out["max_days"] if out["max_days"] in EXPIRY_DAYS else 0
    out["key_in_url"] = bool(out["key_in_url"])
    return out


def save(values, by=None):
    current = get()
    current.update({k: v for k, v in values.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": current, "updated_by": by})
    return get()


def expiry_choices(cfg=None):
    """[(days, label)] a person may choose from when making a key."""
    cfg = cfg or get()
    labels = {0: "Never", 30: "30 days", 90: "90 days", 365: "1 year"}
    allowed = [d for d in EXPIRY_DAYS if d and (not cfg["max_days"] or d <= cfg["max_days"])]
    if not cfg["max_days"]:
        allowed.append(0)
    return [(d, labels[d]) for d in allowed]
