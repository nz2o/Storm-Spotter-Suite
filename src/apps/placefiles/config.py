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
    "feeds": [
        "reports",
        "repeaters",
        "stations",
        "notes",
        "places",
        "organizations",
        "districts",
        "counties",
        "people",  # only for those who can see the People positions layer
    ],  # fmt: skip
    # The topics that existed when an administrator last saved the list: a topic added
    # since (e.g. "places") starts on until they choose.
    "feeds_seen": [],
    # Who may use them: "key" (each person's private link, from their profile) or "open"
    # (storm reports and repeaters also at a plain link anyone can use, as the public map
    # shows them; net stations and notes always need a person's link).
    "feed_access": "key",
    # Storm reports from the last this many hours (a link may ask for another of the map's
    # choices with ?hours=).
    "feed_hours": 3,
    # How often GR fetches them again (seconds; the placefile's RefreshSeconds).
    "feed_refresh": 60,
    # Place lists (FR-90/91, FR-181/182): how many lists each person may have, places per
    # list, corners per area, and icons each person may upload.
    "list_max": 20,
    "list_items_max": 500,
    "area_points_max": 1000,
    "icon_max": 50,
    # Slack channel told about new requests to make a list public ("" = none).
    "list_review_channel": "",
}
# (code, label, needs a person's link even when feed_access is "open")
FEED_TOPICS = [
    ("reports", "Storm reports", False),
    ("repeaters", "Repeaters", False),
    ("stations", "Net stations", True),
    ("notes", "Net notes and traffic", True),
    ("places", "Place lists (own and public)", True),
    ("organizations", "Organizations (their areas and roles)", False),
    ("districts", "Coordination districts", False),
    ("counties", "District counties and county coordinators", False),
    ("people", "People positions (best known, some guesswork)", True),
]
FEED_LABELS = {code: label for code, label, _ in FEED_TOPICS}
FEED_ACCESS_CHOICES = [
    ("key", "Each person's private link only (from their profile)"),
    ("open", "Also a plain link for storm reports and repeaters (anyone can use it)"),
]
FEED_REFRESH_CHOICES = [30, 60, 120, 300]
USER_MAX_CHOICES = [0, 1, 3, 5, 10, 20, 50]
MAX_MB_CHOICES = [2, 5, 10, 20, 50]
LIST_MAX_CHOICES = [0, 5, 10, 20, 50, 100]
LIST_ITEMS_CHOICES = [50, 100, 250, 500, 1000, 2500]
AREA_POINTS_CHOICES = [100, 250, 500, 1000, 2500]
ICON_MAX_CHOICES = [0, 10, 25, 50, 100]
_CHOICES = {
    "list_max": LIST_MAX_CHOICES,
    "list_items_max": LIST_ITEMS_CHOICES,
    "area_points_max": AREA_POINTS_CHOICES,
    "icon_max": ICON_MAX_CHOICES,
}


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
    seen = value["feeds_seen"] if isinstance(value["feeds_seen"], list) else []
    if row and isinstance(row.value, dict) and "feeds" in row.value:
        # Saved before a topic existed: the new topic is on.
        known = set(seen) or {"reports", "repeaters", "stations", "notes"}
        feeds = [*feeds, *(code for code, _, _ in FEED_TOPICS if code not in known)]
    value["feeds"] = [code for code, _, _ in FEED_TOPICS if code in feeds]
    if value["feed_access"] not in dict(FEED_ACCESS_CHOICES):
        value["feed_access"] = DEFAULTS["feed_access"]
    from apps.reports.feed import REPORT_HOURS

    if value["feed_hours"] not in REPORT_HOURS:
        value["feed_hours"] = DEFAULTS["feed_hours"]
    if value["feed_refresh"] not in FEED_REFRESH_CHOICES:
        value["feed_refresh"] = DEFAULTS["feed_refresh"]
    for key, choices in _CHOICES.items():
        if value[key] not in choices:
            value[key] = DEFAULTS[key]
    channel = value["list_review_channel"]
    value["list_review_channel"] = channel.strip()[:80] if isinstance(channel, str) else ""
    return value


def max_bytes():
    return get()["max_mb"] * 1024 * 1024


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
