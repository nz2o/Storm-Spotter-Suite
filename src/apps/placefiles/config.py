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
    # The site's own data as GR placefiles (FR-79), one file per topic. Which topics are on:
    "feeds": ["reports", "repeaters", "stations", "notes"],
    # Who may use them: "key" (each person's private link, from their profile) or "open"
    # (storm reports and repeaters also at a plain link anyone can use, as the public map
    # shows them; net stations and notes always need a person's link).
    "feed_access": "key",
    # Storm reports from the last this many hours (a link may ask for another of the map's
    # choices with ?hours=).
    "feed_hours": 3,
    # How often GR fetches them again (seconds; the placefile's RefreshSeconds).
    "feed_refresh": 60,
}
# (code, label, needs a person's link even when feed_access is "open")
FEED_TOPICS = [
    ("reports", "Storm reports", False),
    ("repeaters", "Repeaters", False),
    ("stations", "Net stations", True),
    ("notes", "Net notes and traffic", True),
]
FEED_LABELS = {code: label for code, label, _ in FEED_TOPICS}
FEED_ACCESS_CHOICES = [
    ("key", "Each person's private link only (from their profile)"),
    ("open", "Also a plain link for storm reports and repeaters (anyone can use it)"),
]
FEED_REFRESH_CHOICES = [30, 60, 120, 300]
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
    feeds = value["feeds"] if isinstance(value["feeds"], list) else DEFAULTS["feeds"]
    value["feeds"] = [code for code, _, _ in FEED_TOPICS if code in feeds]
    if value["feed_access"] not in dict(FEED_ACCESS_CHOICES):
        value["feed_access"] = DEFAULTS["feed_access"]
    from apps.reports.feed import REPORT_HOURS

    if value["feed_hours"] not in REPORT_HOURS:
        value["feed_hours"] = DEFAULTS["feed_hours"]
    if value["feed_refresh"] not in FEED_REFRESH_CHOICES:
        value["feed_refresh"] = DEFAULTS["feed_refresh"]
    return value


def max_bytes():
    return get()["max_mb"] * 1024 * 1024


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
