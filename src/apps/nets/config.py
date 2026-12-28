"""Net settings an administrator sets in Config → Nets (stored in core_site_setting)."""

from apps.core.models import SiteSetting

KEY = "nets.settings"
START_RULES = {
    "warning": "Approved users, while a watch or warning is active (recommended)",
    "anyone": "Any approved user, any time",
    "role": "Only people with the Net control role",
}
POLL_SECONDS = (3, 5, 10, 15)
ID_MINUTES = (0, 5, 10, 15, 20, 30)  # 0: no station ID timer
# Regulars (owner request 2026-12-27): people who checked in to the same net before drop off
# the list after this many days without checking in.
REGULARS_DAYS = (30, 60, 90, 120, 180, 365)
# Station ID: amateur every 10 minutes (§97.119), GMRS every 15 (§95.1751); chat nets none.
DEFAULTS = {
    "start_rule": "warning",
    "poll_seconds": 5,
    "recent_checkouts": 10,
    "id_minutes": 10,
    "gmrs_id_minutes": 15,
    "notice_stream": "",  # relay stream code; "" = no net-opened notice
    "regulars_days": 90,
}


def get():
    row = SiteSetting.read(KEY)
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["start_rule"] not in START_RULES:
        value["start_rule"] = DEFAULTS["start_rule"]
    if value["poll_seconds"] not in POLL_SECONDS:
        value["poll_seconds"] = DEFAULTS["poll_seconds"]
    for key in ("id_minutes", "gmrs_id_minutes"):
        if value[key] not in ID_MINUTES:
            value[key] = DEFAULTS[key]
    if value["regulars_days"] not in REGULARS_DAYS:
        value["regulars_days"] = DEFAULTS["regulars_days"]
    if not isinstance(value["notice_stream"], str):
        value["notice_stream"] = ""
    if not isinstance(value["recent_checkouts"], int) or not 0 <= value["recent_checkouts"] <= 50:
        value["recent_checkouts"] = DEFAULTS["recent_checkouts"]
    return value


def id_minutes(net, settings_=None):
    """The station ID reminder for this net's service (0 = none)."""
    settings_ = settings_ or get()
    return {"amateur": settings_["id_minutes"], "gmrs": settings_["gmrs_id_minutes"]}.get(
        net.service, 0
    )


def save(by, **values):
    current = get()
    current.update({k: v for k, v in values.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": current, "updated_by": by})
