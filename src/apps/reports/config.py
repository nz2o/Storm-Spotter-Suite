"""Report settings an administrator sets in Config → Reports (stored in core_site_setting):
which geocoders turn typed locations into map points, the default time zone, how long
spotters can edit their own reports (FR-66), and the per-person look-up and report limits."""

from apps.core import timezones
from apps.core.models import SiteSetting

KEY = "reports.settings"
GEOCODER_ORDERS = {
    "census,nominatim": "US Census, then OpenStreetMap Nominatim (recommended)",
    "nominatim,census": "OpenStreetMap Nominatim, then US Census",
    "census": "US Census only",
    "nominatim": "OpenStreetMap Nominatim only",
    "off": "Off: typed locations aren't put on the map",
}
# FR-66 (owner decision 2026-12-04): a spotter can edit their own report for this long after
# sending it; a report in a net also locks when that net is secured, whichever comes first.
EDIT_MINUTES = {
    0: "Off: reports can't be edited",
    30: "30 minutes",
    60: "1 hour",
    120: "2 hours",
    240: "4 hours",
    720: "12 hours",
    1440: "24 hours",
}
# Once net control has dispositioned a report (relayed, not relayed, rejected).
EDIT_AFTER_DISPOSITION = {
    "lock": "Lock it: what net control acted on stays the record",
    "allow": "Allow edits; net control's queue marks it “edited after” so they can follow up",
}
# Per-person limits that keep one busy (or stuck) device from using up the free geocoders'
# allowance or flooding Slack: (lowest, highest) an administrator may set.
LIMIT_RANGES = {
    "lookups_per_minute": (1, 600),  # report form + My places, each counted separately
    "reports_per_hour": (1, 500),
}
DEFAULTS = {
    "geocoders": "census,nominatim",
    "default_tz": timezones.DEFAULT,
    "edit_minutes": 120,
    "edit_after_disposition": "lock",
    "lookups_per_minute": 30,
    "reports_per_hour": 30,
}


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["geocoders"] not in GEOCODER_ORDERS:
        value["geocoders"] = DEFAULTS["geocoders"]
    if not timezones.valid(value["default_tz"]):
        value["default_tz"] = DEFAULTS["default_tz"]
    if value["edit_minutes"] not in EDIT_MINUTES:
        value["edit_minutes"] = DEFAULTS["edit_minutes"]
    if value["edit_after_disposition"] not in EDIT_AFTER_DISPOSITION:
        value["edit_after_disposition"] = DEFAULTS["edit_after_disposition"]
    for key, (low, high) in LIMIT_RANGES.items():
        n = value[key]
        if isinstance(n, bool) or not isinstance(n, int) or not low <= n <= high:
            value[key] = DEFAULTS[key]
    return value


def save(geocoders=None, default_tz=None, by=None, **more):
    """Change the given settings; the rest keep their current values."""
    value = get()
    if geocoders is not None:
        value["geocoders"] = geocoders
    if default_tz is not None:
        value["default_tz"] = default_tz
    value.update({k: v for k, v in more.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})


def geocoders():
    order = get()["geocoders"]
    return [] if order == "off" else order.split(",")


def user_time_zone(user):
    """The zone a person enters times in: their profile's, else the site default."""
    zone = getattr(user, "time_zone", "") or ""
    return zone if timezones.valid(zone) else get()["default_tz"]
