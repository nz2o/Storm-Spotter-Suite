"""FCC ULS settings (FR-24 to FR-26, FR-10), set in Config → Map → FCC ULS Data and
stored in core_site_setting "uls.settings". Off by default (owner decision 2026-12-14): an
administrator turns it on.

Every license in the country is kept (owner decision 2026-12-17: it saves a second download
when states change, and callsign checks work for anyone); only the chosen states are
geocoded, unless "geocode every state" is on.
"""

from apps.core.models import SiteSetting

KEY = "uls.settings"
STATE_KEY = "uls.state"

US_STATES = [
    ("AL", "Alabama"), ("AK", "Alaska"), ("AZ", "Arizona"), ("AR", "Arkansas"),
    ("CA", "California"), ("CO", "Colorado"), ("CT", "Connecticut"), ("DE", "Delaware"),
    ("DC", "District of Columbia"), ("FL", "Florida"), ("GA", "Georgia"), ("HI", "Hawaii"),
    ("ID", "Idaho"), ("IL", "Illinois"), ("IN", "Indiana"), ("IA", "Iowa"), ("KS", "Kansas"),
    ("KY", "Kentucky"), ("LA", "Louisiana"), ("ME", "Maine"), ("MD", "Maryland"),
    ("MA", "Massachusetts"), ("MI", "Michigan"), ("MN", "Minnesota"), ("MS", "Mississippi"),
    ("MO", "Missouri"), ("MT", "Montana"), ("NE", "Nebraska"), ("NV", "Nevada"),
    ("NH", "New Hampshire"), ("NJ", "New Jersey"), ("NM", "New Mexico"), ("NY", "New York"),
    ("NC", "North Carolina"), ("ND", "North Dakota"), ("OH", "Ohio"), ("OK", "Oklahoma"),
    ("OR", "Oregon"), ("PA", "Pennsylvania"), ("RI", "Rhode Island"),
    ("SC", "South Carolina"), ("SD", "South Dakota"), ("TN", "Tennessee"), ("TX", "Texas"),
    ("UT", "Utah"), ("VT", "Vermont"), ("VA", "Virginia"), ("WA", "Washington"),
    ("WV", "West Virginia"), ("WI", "Wisconsin"), ("WY", "Wyoming"), ("PR", "Puerto Rico"),
    ("VI", "U.S. Virgin Islands"), ("GU", "Guam"), ("AS", "American Samoa"),
    ("MP", "Northern Mariana Islands"),
]  # fmt: skip
STATE_CODES = {code for code, _ in US_STATES}

GEOCODERS = {
    "census": "US Census batch geocoder (recommended)",
    "census,nominatim": "US Census, then OpenStreetMap Nominatim for its misses (at most 300 "
    "an hour: Nominatim's policy discourages bulk use)",
    "off": "No geocoder: ZIP code centres only",
}
# The local TIGER geocoder's choices (offered only while it's installed: apps.uls.tiger).
TIGER_GEOCODERS = {
    "tiger,census": "Local TIGER geocoder, then US Census for its misses (recommended "
    "once your states are loaded)",
    "tiger": "Local TIGER geocoder only (addresses in states not loaded wait)",
}


def geocoder_choices():
    """The geocoder choices for this site: the TIGER ones first while it's installed."""
    from . import tiger

    return {**TIGER_GEOCODERS, **GEOCODERS} if tiger.installed() else dict(GEOCODERS)


# Where the files come from (owner request 2026-12-23): the FCC refuses some hosting
# providers' addresses, so a site can take them by hand instead (apps.uls.upload).
FETCH = {
    "fcc": "Download them from the FCC automatically (recommended)",
    "manual": "By hand only: I upload them below (the FCC refuses this server)",
}
FULL_EVERY = {7: "Every week (recommended)", 14: "Every 2 weeks", 30: "Every 30 days"}
# Callsign checks (FR-186): ⏳ for a license expiring within this many days (owner request
# 2026-12-21); 0: off, ✅ until it expires. Licenses can be renewed in the last 90 days.
EXPIRING_DAYS = {
    0: "Off",
    30: "30 days (recommended)",
    60: "60 days",
    90: "90 days (when renewal opens)",
}
# Geocodio's free tier is 2,500 lookups a day (it resets at midnight UTC); manual lookups
# stop at the limit chosen here, so the free tier isn't exceeded.
GEOCODIO_DAILY = {
    100: "100 a day",
    500: "500 a day",
    1000: "1,000 a day",
    2500: "2,500 a day (the free tier)",
}
# Geoapify's free plan is 3,000 credits a day (a lookup is one), with attribution.
GEOAPIFY_DAILY = {
    500: "500 a day",
    1000: "1,000 a day",
    3000: "3,000 a day (the free plan)",
}
# Keyed geocoders for manual lookups: their own secret rows (core_site_setting), and how
# many a day.
KEYED = {"geocodio": GEOCODIO_DAILY, "geoapify": GEOAPIFY_DAILY}
API_KEY_ROWS = {"geocodio": "uls.geocodio", "geoapify": "uls.geoapify"}
RETRY_DAYS = {
    30: "After 30 days",
    90: "After 90 days (recommended)",
    180: "After 180 days",
    365: "After a year",
    0: "Never",
}
MIN_ZOOM = {
    0: "Any zoom (grouped into counts when zoomed out)",
    5: "5 (several states)",
    6: "6 (a large state)",
    7: "7 (a state)",
    8: "8 (a region)",
    9: "9 (a few counties, recommended)",
    10: "10 (a county)",
    11: "11 (a town)",
    12: "12 (part of a town)",
}
GROUPING = {
    "areas": "Shaded areas: counties, then ZIP codes, as you zoom in (recommended)",
    "bubbles": "Count bubbles",
    "off": "Don't group: single markers, at most 3,000 a view",
}
AREA_ZOOMS = {z: f"Zoom {z}" for z in range(5, 15)}
GEOCODE_MINUTES = {5: "5 minutes", 10: "10 minutes", 20: "20 minutes (recommended)",
                   30: "30 minutes", 45: "45 minutes"}  # fmt: skip
AUDIENCES = {
    "registered": "Signed-in users (recommended)",
    "everyone": "Everyone, signed in or not",
    "admins": "Administrators only",
}
DEFAULTS = {
    "enabled": False,
    # Which licenses (owner request 2026-12-17: GMRS too, as a choice; off by default).
    "amateur": True,
    "gmrs": False,
    # None: not chosen yet, so the selected NWS offices' states are suggested and used.
    "states": None,
    "geocode_all": False,
    "geocoders": "census",
    "daily": True,
    "fetch": "fcc",
    "full_every": 7,
    "retry_days": 90,
    "audience": "registered",
    "layer_default_on": False,
    "show_approximate": False,
    # The zoom from which the layer shows (owner request 2026-12-17); 0: any zoom, with
    # operators grouped into count bubbles in wide views.
    "min_zoom": 0,
    # How the layer groups operators when zoomed out or busy (owner requests 2026-12-17):
    # "areas" (counties, then ZIP codes, shaded by count), "bubbles" (count bubbles) or "off"
    # (single markers, at most views.MAX_ROWS a view).
    "grouping": "areas",
    # With areas: ZIP codes from this zoom (counties below it), single markers from this one.
    "zip_zoom": 8,
    # How long each geocoding run may take (owner request 2026-12-17: it shouldn't run away).
    "geocode_minutes": 20,
    "marker_zoom": 10,
    "expiring_days": 30,
    "geocodio_daily": 2500,
    "geoapify_daily": 3000,
}
# Nominatim allows one request a second, so it only gets the Census misses, this many a run.
NOMINATIM_PER_RUN = 300


def office_states():
    """The states of the NWS offices this site has selected (a sensible default)."""
    from apps.alerts.models import Office

    found = set()
    for states in Office.objects.filter(is_selected=True).values_list("states", flat=True):
        found.update(s for s in (states or []) if s in STATE_CODES)
    return sorted(found)


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["geocoders"] not in geocoder_choices():  # e.g. TIGER since uninstalled
        value["geocoders"] = DEFAULTS["geocoders"]
    if value["fetch"] not in FETCH:
        value["fetch"] = DEFAULTS["fetch"]
    if value["full_every"] not in FULL_EVERY:
        value["full_every"] = DEFAULTS["full_every"]
    if value["retry_days"] not in RETRY_DAYS:
        value["retry_days"] = DEFAULTS["retry_days"]
    for name, choices in KEYED.items():
        if value[f"{name}_daily"] not in choices:
            value[f"{name}_daily"] = DEFAULTS[f"{name}_daily"]
    if value["expiring_days"] not in EXPIRING_DAYS:
        value["expiring_days"] = DEFAULTS["expiring_days"]
    if value["grouping"] is True or value["grouping"] is False:  # the earlier on/off setting
        value["grouping"] = "areas" if value["grouping"] else "off"
    if value["grouping"] not in GROUPING:
        value["grouping"] = DEFAULTS["grouping"]
    if value["geocode_minutes"] not in GEOCODE_MINUTES:
        value["geocode_minutes"] = DEFAULTS["geocode_minutes"]
    for key in ("zip_zoom", "marker_zoom"):
        if value[key] not in AREA_ZOOMS:
            value[key] = DEFAULTS[key]
    if value["marker_zoom"] < value["zip_zoom"]:
        value["marker_zoom"] = value["zip_zoom"]
    if value["min_zoom"] not in MIN_ZOOM:
        value["min_zoom"] = DEFAULTS["min_zoom"]
    if value["audience"] not in AUDIENCES:
        value["audience"] = DEFAULTS["audience"]
    value["states_chosen"] = value["states"] is not None
    states = value["states"] if value["states"] is not None else office_states()
    value["states"] = sorted({s for s in states if s in STATE_CODES})
    return value


def save(by=None, **changes):
    current = get()
    value = {k: v for k, v in current.items() if k in DEFAULTS}
    if not current["states_chosen"]:
        value["states"] = None  # still following the offices until states are chosen
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


def geocoders(cfg=None):
    cfg = cfg or get()
    return [] if cfg["geocoders"] == "off" else cfg["geocoders"].split(",")


SERVICE_LABELS = {"amateur": "Amateur", "gmrs": "GMRS"}


def services(cfg=None):
    """The services kept: ["amateur"], ["gmrs"] or both (none while the sync is off)."""
    cfg = cfg or get()
    if not cfg["enabled"]:
        return []
    return [s for s in ("amateur", "gmrs") if cfg[s]]


def state():
    """What the refresh job has done, per service: {"amateur": {...}, "gmrs": {...}} with
    each file's Last-Modified time, so the same file isn't loaded twice."""
    row = SiteSetting.objects.filter(key=STATE_KEY).first()
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def set_state(**changes):
    value = state()
    value.update(changes)
    SiteSetting.objects.update_or_create(key=STATE_KEY, defaults={"value": value})
    return value


def service_state(service):
    """One service's {"full_modified", "full_loaded_at", "daily_modified"} (ISO times)."""
    value = state().get(service)
    return dict(value) if isinstance(value, dict) else {}


def set_service_state(service, **changes):
    value = service_state(service)
    value.update(changes)
    return set_state(**{service: value})


def api_key(name):
    """A keyed geocoder's API key ("" if none, or it can't be decrypted)."""
    from apps.core.crypto import SecretUnavailable, decrypt

    row = SiteSetting.objects.filter(key=API_KEY_ROWS[name]).first()
    if not row or not isinstance(row.value, dict):
        return ""
    try:
        return decrypt(row.value.get("key_encrypted", ""))
    except SecretUnavailable:
        return ""


def set_api_key(name, text, by=None):
    """Store a new key (encrypted), or remove it with ""."""
    from apps.core.crypto import encrypt

    if not text:
        SiteSetting.objects.filter(key=API_KEY_ROWS[name]).delete()
        return
    SiteSetting.objects.update_or_create(
        key=API_KEY_ROWS[name],
        defaults={"value": {"key_encrypted": encrypt(text)}, "is_secret": True, "updated_by": by},
    )
