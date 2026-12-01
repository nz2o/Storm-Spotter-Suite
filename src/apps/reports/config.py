"""Report settings an administrator sets in Config → Reports (stored in core_site_setting):
which geocoders turn typed locations into map points, and the default time zone."""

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
DEFAULTS = {"geocoders": "census,nominatim", "default_tz": timezones.DEFAULT}


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["geocoders"] not in GEOCODER_ORDERS:
        value["geocoders"] = DEFAULTS["geocoders"]
    if not timezones.valid(value["default_tz"]):
        value["default_tz"] = DEFAULTS["default_tz"]
    return value


def save(geocoders, default_tz, by):
    SiteSetting.objects.update_or_create(
        key=KEY,
        defaults={"value": {"geocoders": geocoders, "default_tz": default_tz}, "updated_by": by},
    )


def geocoders():
    order = get()["geocoders"]
    return [] if order == "off" else order.split(",")


def user_time_zone(user):
    """The zone a person enters times in: their profile's, else the site default."""
    zone = getattr(user, "time_zone", "") or ""
    return zone if timezones.valid(zone) else get()["default_tz"]
