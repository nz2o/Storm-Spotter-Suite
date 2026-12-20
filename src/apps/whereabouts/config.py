"""People positions settings (owner request 2026-12-18), set in Config → Map → People
positions and stored in core_site_setting "whereabouts.settings". Off by default; when on,
administrators only unless widened here."""

from apps.core.models import SiteSetting

KEY = "whereabouts.settings"

AUDIENCES = {
    "admins": "Administrators only (recommended)",
    "managers": "Administrators and Net Managers",
    "signed_in": "Everyone signed in",
}
WINDOWS = {60: "1 hour", 90: "1½ hours", 120: "2 hours (recommended)", 180: "3 hours"}
# 0: no limit (owner request 2026-12-18: unlimited draw distance, as a choice).
RADII = {25: "25 miles", 50: "50 miles (recommended)", 100: "100 miles", 200: "200 miles",
         0: "No limit"}  # fmt: skip
FEED_MAX = {1000: "1,000", 2500: "2,500", 5000: "5,000 (recommended)", 10000: "10,000",
            0: "No limit"}  # fmt: skip
MAP_MAX = {25000: "25,000", 50000: "50,000", 100000: "100,000 (recommended)",
           250000: "250,000", 0: "No limit (over a million licences: slow)"}  # fmt: skip
ALERT_SLACK_MAX = {10: "10", 25: "25 (recommended)", 50: "50"}

DEFAULTS = {
    "enabled": False,
    "audience": "admins",
    "window": 120,  # minutes: a position this recent is current
    "sn_placefile": None,  # the Spotter Network placefile's id (None: found by its address)
    "feed_fallbacks": True,  # the placefile also has Home and FCC addresses, near GR's spot
    "feed_radius": 50,
    "feed_max": 5000,
    # The map's FCC addresses per view (0: no limit).
    "map_max": 100000,
    # Alert lists (owner request 2026-12-19): list who and what is inside each alert in its
    # Slack post too (the app always lists it, for those who may see this layer).
    "alert_slack": False,
    "alert_slack_max": 25,  # lines; the rest are counted
}
_CHOICES = {"audience": AUDIENCES, "window": WINDOWS, "feed_radius": RADII, "feed_max": FEED_MAX,
            "map_max": MAP_MAX, "alert_slack_max": ALERT_SLACK_MAX}  # fmt: skip


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    for key, choices in _CHOICES.items():
        if value[key] not in choices:
            value[key] = DEFAULTS[key]
    value["enabled"] = bool(value["enabled"])
    value["feed_fallbacks"] = bool(value["feed_fallbacks"])
    value["alert_slack"] = bool(value["alert_slack"])
    if not isinstance(value["sn_placefile"], int):
        value["sn_placefile"] = None
    return value


def save(by=None, **changes):
    value = {k: v for k, v in get().items() if k in DEFAULTS}
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


def visible_to(user, cfg=None):
    """Whether this person may see the layer and its placefile."""
    from apps.accounts.suspension import is_admin
    from apps.nets import access

    cfg = cfg or get()
    if not cfg["enabled"] or user is None or not user.is_authenticated:
        return False
    if not access.can_view(user):
        return False  # suspended, not approved
    if is_admin(user):
        return True
    if cfg["audience"] == "managers":
        return access.is_manager(user)
    return cfg["audience"] == "signed_in"
