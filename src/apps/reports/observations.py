"""What a storm report can say: sources, location methods, observation kinds per group
(NWS SKYWARN reporting criteria for Severe), the NWS hail size chart, the Beaufort scale,
and the "headline" used for the map colour, public list and Slack title.

The report page, server validation, Slack messages and admin all read these tables, so
there is one place to change a label or a range.
"""

from decimal import Decimal

# --- who / how they know -----------------------------------------------------------------

SOURCES = {
    # code: (label, required field or None, allows phone)
    "self": ("Self (I saw it)", None, False),
    "ham": ("3rd party via amateur radio", "callsign", True),
    "public": ("3rd party via member of the public", "name", True),
    "spotter": ("3rd party via trained spotter", "name", True),
    "ema": ("Listening: emergency management (EMA)", None, False),
    "radio": ("Listening: media / broadcast radio", None, False),
    "tv": ("Listening: TV broadcast", None, False),
    "social": ("Listening: social media", "url", False),
}
SOURCE_SHORT = {
    "self": "Self",
    "ham": "3rd party (amateur radio)",
    "public": "3rd party (public)",
    "spotter": "3rd party (trained spotter)",
    "ema": "Heard from emergency management (EMA)",
    "radio": "Heard on radio",
    "tv": "Heard on TV",
    "social": "Seen on social media",
}

LOCATION_MODES = {
    "device": "My location (device)",
    "map_tap": "Pin on the map",
    "cross_streets": "Cross streets",
    "landmark": "Landmark",
}
TEXT_MODES = ("cross_streets", "landmark")

# FR-56: photos are attached (uploads / links), or one of the no-photo answers.
PHOTO_STATUSES = {
    "attached": "Photos attached",
    "slack": "Sent via Slack",
    "on_request": "Available on request — contact me",
    "none": "No photos",
}

# --- groups and kinds -------------------------------------------------------------------

CATEGORIES = {"severe": "Severe", "non_severe": "Non-severe", "misc": "Misc"}

# kind: (category, label, needs description)
KINDS = {
    "tornado": ("severe", "Tornado", False),
    "funnel": ("severe", "Funnel cloud", False),
    "tornado_uncertain": ("severe", "Tornado or funnel (can't tell)", False),
    "wall_cloud": ("severe", "Rotating wall cloud", False),
    "hail": ("severe", "Hail", False),
    "wind": ("severe", "Damaging wind", False),
    "flooding": ("severe", "Flooding", False),
    "damage_wind": ("severe", "Thunderstorm wind damage", True),
    "damage_hail": ("severe", "Hail damage", True),
    "damage_flood": ("severe", "Flood damage", True),
    "structural_damage": ("severe", "Structural damage", True),
    "damage_other": ("severe", "Other damage", True),
    "rain": ("non_severe", "Rain", False),
    "snow": ("non_severe", "Snow", False),
    "sleet": ("non_severe", "Sleet", False),
    "freezing_rain": ("non_severe", "Freezing rain", False),
    "lightning": ("non_severe", "Lightning", False),
    "lightning_damage": ("non_severe", "Lightning damage", True),
    "wind_nonsevere": ("non_severe", "Strong wind (below severe)", False),
    "temperature": ("non_severe", "Temperature", False),
    "fog": ("non_severe", "Dense fog", False),
    "power_outage": ("misc", "Power outage", False),
    "downed_lines": ("misc", "Downed power lines", False),
    "fire": ("misc", "Fire", False),
    "safety": ("misc", "Safety concern", True),
    "wreck": ("misc", "Vehicle wreck", False),
    "road_blocked": ("misc", "Traffic / road blocked", False),
    "other": ("misc", "Other", True),
}
ROTATION_KINDS = ("tornado", "funnel", "tornado_uncertain")  # at most one of these

# NWS hail size chart (inches).
HAIL_CHART = [
    ("pea", "Pea", Decimal("0.25")),
    ("marble", "Marble / mothball", Decimal("0.50")),
    ("dime", "Dime", Decimal("0.70")),
    ("penny", "Penny", Decimal("0.75")),
    ("nickel", "Nickel", Decimal("0.88")),
    ("quarter", "Quarter", Decimal("1.00")),
    ("half_dollar", "Half dollar", Decimal("1.25")),
    ("walnut", "Walnut / ping-pong ball", Decimal("1.50")),
    ("golf_ball", "Golf ball", Decimal("1.75")),
    ("hen_egg", "Hen egg", Decimal("2.00")),
    ("tennis_ball", "Tennis ball", Decimal("2.50")),
    ("baseball", "Baseball", Decimal("2.75")),
    ("tea_cup", "Tea cup", Decimal("3.00")),
    ("grapefruit", "Grapefruit", Decimal("4.00")),
    ("softball", "Softball", Decimal("4.50")),
]
HAIL_BY_CODE = {code: (label, size) for code, label, size in HAIL_CHART}
HAIL_MEASURED = (Decimal("0.25"), Decimal("8"))

SEVERE_WIND_MPH = 58  # NWS severe thunderstorm criterion
# Beaufort force: (name, low mph, high mph or None, what you see on land)
BEAUFORT = {
    6: (
        "Strong breeze",
        25,
        31,
        "Large branches in motion; whistling in wires; umbrellas hard to use",
    ),
    7: ("Near gale", 32, 38, "Whole trees in motion; hard to walk against the wind"),
    8: ("Gale", 39, 46, "Twigs and small branches break off trees; walking is difficult"),
    9: ("Strong gale", 47, 54, "Large branches break; slight structural damage (shingles, signs)"),
    10: ("Storm", 55, 63, "Trees broken or uprooted; considerable structural damage"),
    11: ("Violent storm", 64, 72, "Widespread damage"),
    12: ("Hurricane force", 73, None, "Severe, widespread devastation"),
}
BEAUFORT_SEVERE = (10, 11, 12)
BEAUFORT_NONSEVERE = (6, 7, 8, 9)
WIND_DEVICES = {
    "home_station": "Home weather station",
    "vehicle": "Vehicle-mounted",
    "handheld": "Handheld anemometer",
    "official": "Official / other station",
}
WIND_QUALIFIERS = {"gust": "gust", "sustained": "sustained"}

FLOOD_TYPES = {
    "over_road": "Water over road",
    "in_structures": "Water in structures",
    "rescue": "Rescue needed / people stranded",
    "other": "Other flooding",
}
RAIN_PERIODS = {
    "15m": "in 15 min",
    "30m": "in 30 min",
    "1h": "in 1 hour",
    "3h": "in 3 hours",
    "6h": "in 6 hours",
    "12h": "in 12 hours",
    "24h": "in 24 hours",
    "storm": "storm total",
}
LIGHTNING_FREQUENCY = {
    "occasional": "Occasional (less than 1 a minute)",
    "frequent": "Frequent (1–6 a minute)",
    "continuous": "Continuous (more than 6 a minute)",
}
TEMPERATURE_EXTRA = {"heat_index": "heat index", "wind_chill": "wind chill"}
OUTAGE_EXTENT = {
    "few": "A few homes",
    "neighborhood": "Neighborhood",
    "widespread": "Widespread",
}
ROAD_CAUSES = {
    "trees": "Trees down",
    "power_lines": "Power lines down",
    "water": "Water over road",
    "debris": "Debris",
    "wreck": "Wreck",
    "other": "Other",
}

# --- describing --------------------------------------------------------------------------


def _num(value):
    return f"{Decimal(value).normalize():f}" if value is not None else ""


def beaufort_text(force):
    name, low, high, _ = BEAUFORT[force]
    mph = f"{low}–{high} mph" if high else f"{low}+ mph"
    return f"Beaufort {force}, {name.lower()} ({mph})"


def describe(obs):
    """One line for an observation (Slack, My reports, admin). obs: Observation-like."""
    kind = obs.kind
    label = KINDS[kind][1]
    parts = [label]
    if kind == "hail":
        if obs.method == "chart" and obs.detail in HAIL_BY_CODE:
            parts = [f"Hail {_num(obs.value)} in ({HAIL_BY_CODE[obs.detail][0].lower()})"]
        else:
            parts = [f"Hail {_num(obs.value)} in, measured"]
    elif kind in ("wind", "wind_nonsevere"):
        if obs.method == "measured":
            device = WIND_DEVICES.get(obs.detail, "")
            parts.append(
                f"measured {_num(obs.value)} mph {WIND_QUALIFIERS.get(obs.qualifier, '')}".rstrip()
                + (f" ({device.lower()})" if device else "")
            )
        elif obs.beaufort is not None:
            parts.append(f"estimated {beaufort_text(obs.beaufort)}")
    elif kind == "flooding":
        parts.append(FLOOD_TYPES.get(obs.detail, "").lower())
        if obs.value is not None:
            parts.append(f"{_num(obs.value)} in deep")
    elif kind == "rain" and obs.value is not None:
        parts.append(f"{_num(obs.value)} in {RAIN_PERIODS.get(obs.detail, '')}".rstrip())
    elif kind == "snow":
        if obs.value is not None:
            parts.append(f"{_num(obs.value)} in on the ground")
        if obs.value2 is not None:
            parts.append(f"falling {_num(obs.value2)} in/hour")
    elif kind in ("sleet", "freezing_rain") and obs.value is not None:
        parts.append(f"{_num(obs.value)} in" + (" of ice" if kind == "freezing_rain" else ""))
    elif kind == "lightning" and obs.detail:
        parts.append(LIGHTNING_FREQUENCY.get(obs.detail, "").split(" (")[0].lower())
    elif kind == "temperature" and obs.value is not None:
        parts = [f"Temperature {_num(obs.value)}°F"]
        if obs.value2 is not None and obs.qualifier in TEMPERATURE_EXTRA:
            parts.append(f"{TEMPERATURE_EXTRA[obs.qualifier]} {_num(obs.value2)}°F")
    elif kind == "fog" and obs.value is not None:
        parts.append(f"visibility {_num(obs.value)} mi")
    elif kind == "power_outage" and obs.detail:
        parts.append(OUTAGE_EXTENT.get(obs.detail, "").lower())
    elif kind == "road_blocked" and obs.detail:
        parts.append(ROAD_CAUSES.get(obs.detail, "").lower())
    text = ", ".join(p for p in parts if p)
    if obs.description:
        text += f": {obs.description}"
    return text


# --- headline ---------------------------------------------------------------------------

# Map/list/Slack headline: (hazard code for colour + filter, magnitude) from the most
# significant observation.
_HEADLINE_ORDER = [
    ("tornado", "tornado_funnel"),
    ("tornado_uncertain", "tornado_funnel"),
    ("funnel", "tornado_funnel"),
    ("wall_cloud", "tornado_funnel"),
    ("hail", "hail"),
    ("wind", "wind_damage"),
    ("damage_wind", "wind_damage"),
    ("structural_damage", "wind_damage"),
    ("flooding", "flooding"),
    ("damage_flood", "flooding"),
    ("damage_hail", "hail"),
    ("damage_other", "wind_damage"),
]


def headline(category, observations):
    """(hazard_code, magnitude, title) for a report's observations."""
    by_kind = {o.kind: o for o in observations}
    hazard, magnitude = None, None
    for kind, code in _HEADLINE_ORDER:
        if kind in by_kind:
            hazard = code
            obs = by_kind[kind]
            if kind == "hail":
                magnitude = obs.value
            elif kind == "wind" and obs.method == "measured":
                magnitude = obs.value
            break
    if hazard is None:
        hazard = "non_severe" if category == "non_severe" else "misc"
    ordered = sorted(observations, key=lambda o: list(KINDS).index(o.kind))
    names = []
    for o in ordered:
        if o.kind == "hail":
            size = f" {_num(o.value)} in" if o.value is not None else ""
            names.append(f"HAIL{size}")
        elif o.kind == "wind" and o.method == "measured":
            names.append(f"WIND {_num(o.value)} MPH")
        else:
            names.append(KINDS[o.kind][1].upper())
    title = " + ".join(names[:3]) + (f" + {len(names) - 3} more" if len(names) > 3 else "")
    return hazard, magnitude, title or CATEGORIES.get(category, "").upper()


def short_label(observations):
    """'Tornado + Hail 1.75 in' for lists and map popups."""
    ordered = sorted(observations, key=lambda o: list(KINDS).index(o.kind))
    names = []
    for o in ordered:
        if o.kind == "hail" and o.value is not None:
            names.append(f"Hail {_num(o.value)} in")
        elif o.kind == "wind" and o.method == "measured":
            names.append(f"Wind {_num(o.value)} mph")
        else:
            names.append(KINDS[o.kind][1])
    return " + ".join(names[:3]) + (f" + {len(names) - 3} more" if len(names) > 3 else "")
