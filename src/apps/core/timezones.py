"""Time zones people can pick for entering local times (storm reports). Times are stored
in UTC; these only convert what a person types."""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

US_ZONES = [
    ("America/New_York", "Eastern"),
    ("America/Chicago", "Central"),
    ("America/Denver", "Mountain"),
    ("America/Phoenix", "Mountain, no DST (Arizona)"),
    ("America/Los_Angeles", "Pacific"),
    ("America/Anchorage", "Alaska"),
    ("Pacific/Honolulu", "Hawaii"),
    ("America/Puerto_Rico", "Atlantic (Puerto Rico, USVI)"),
    ("Pacific/Guam", "Chamorro (Guam, CNMI)"),
    ("Pacific/Pago_Pago", "Samoa"),
]
LABELS = dict(US_ZONES)
DEFAULT = "America/Chicago"


def valid(name):
    if name not in LABELS:
        return False
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return False
    return True


def label(name):
    return f"{LABELS.get(name, name)} Time ({name})"
