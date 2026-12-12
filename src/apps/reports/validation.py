"""Validate a storm report from the report page (JSON, FR-131/132).

Payload (all strings unless noted):

    client_id, alert_id, test_event, acknowledged (bool)
    source: {type, name, callsign, phone, url, comment}
    location: {mode, lat, lon, accuracy_m, street1, street2, landmark, city, state, comment}
    observed_local: "YYYY-MM-DDTHH:MM" in time_zone (the reporter's local time)
    time_zone: IANA name shown on the page
    category: severe | non_severe | misc
    observations: [{kind, value, value2, method, beaufort, detail, qualifier, description}]
    notes
    casualties: {injuries, fatalities, notes}       (severe only; never published)
    photos: {status, urls: [..], files: n, remove: [photo ids]}   (FR-56; optional)

clean_report() returns {"fields", "observations", "casualties", "photos"} or raises Invalid with
{field: message}. The browser checks the same rules first; this is the authority.
"""

import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.alerts.models import Alert
from apps.core import timezones

from . import observations as O

MAX_AGE = timedelta(hours=48)
MAX_FUTURE = timedelta(minutes=10)
NOTES_MAX, TEXT_MAX = 4000, 500
STATE_RE = re.compile(r"^[A-Z]{2}$")
CALLSIGN_RE = re.compile(r"^[A-Z0-9/]{3,10}$")


class Invalid(Exception):
    def __init__(self, errors):
        super().__init__("invalid report")
        self.errors = errors


def _text(value, limit=TEXT_MAX):
    return str(value or "").strip()[:limit]


def _decimal(value, low=None, high=None):
    """Decimal or None for blank; raises ValueError when not a number or out of range."""
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Enter a number.") from exc
    if not number.is_finite():
        raise ValueError("Enter a number.")
    if (low is not None and number < low) or (high is not None and number > high):
        raise ValueError(f"Between {low} and {high}.")
    return number.quantize(Decimal("0.01"))


def test_title(event_type_id):
    """What a test report was filed from, e.g. "Tornado Warning (test)"."""
    from apps.alerts.models import EventType

    try:
        event_type = EventType.objects.filter(pk=int(event_type_id)).first()
    except (TypeError, ValueError):
        event_type = None
    return f"{event_type.name} (test)" if event_type else "Test alert"


# --- sections ---------------------------------------------------------------------------


def _source(data, errors, out):
    from django.core.exceptions import ValidationError

    from apps.accounts.forms import normalize_phone

    src = data.get("source") or {}
    kind = src.get("type") or "self"
    if kind not in O.SOURCES:
        errors["source"] = "Pick where this report came from."
        return
    out["source"] = kind
    _, required, allows_phone = O.SOURCES[kind]
    out["source_name"] = _text(src.get("name"), 150) if kind in ("public", "spotter") else ""
    callsign = _text(src.get("callsign"), 10).upper() if kind == "ham" else ""
    out["source_callsign"] = callsign
    url = _text(src.get("url"), 500) if kind == "social" else ""
    out["source_url"] = url
    out["source_comment"] = _text(src.get("comment")) if kind == "social" else ""
    out["source_phone"] = ""
    if allows_phone and src.get("phone"):
        try:
            out["source_phone"] = normalize_phone(src.get("phone"))
        except ValidationError:
            errors["source_phone"] = "Enter a valid phone number, e.g. 205-555-1234."
    if required == "callsign":
        if not callsign:
            errors["source_callsign"] = "Enter their callsign."
        elif not CALLSIGN_RE.match(callsign):
            errors["source_callsign"] = "That doesn't look like a callsign."
    if required == "name" and not out["source_name"]:
        errors["source_name"] = "Enter their name."
    if required == "url":
        if not url:
            errors["source_url"] = "Paste the link to the post."
        elif not re.match(r"^https?://", url):
            errors["source_url"] = "The link should start with https://."


def _location(data, errors, out):
    loc = data.get("location") or {}
    mode = loc.get("mode")
    if mode not in O.LOCATION_MODES:
        errors["location"] = "Choose how to give the location."
        return
    out["location_mode"] = mode
    for key in ("street1", "street2", "landmark", "city", "state"):
        out[f"location_{key}"] = ""
    out["location_comment"] = _text(loc.get("comment"))
    out["location"], out["location_source"], out["location_accuracy_m"] = None, "", None
    out["location_approximate"] = False
    if mode in ("device", "map_tap"):
        try:
            lat, lon = float(loc.get("lat")), float(loc.get("lon"))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except (TypeError, ValueError):
            errors["location"] = "Use your location or tap the map to place the pin."
            return
        out["location"] = Point(lon, lat, srid=4326)
        out["location_source"] = mode
        try:
            accuracy = loc.get("accuracy_m")
            if accuracy not in (None, "") and mode == "device":
                out["location_accuracy_m"] = max(0, min(int(float(accuracy)), 100000))
        except (TypeError, ValueError):
            pass
        out["location_text"] = out["location_comment"][:200]  # the only words for a pin
        out["geocode_status"] = "not_needed"
        return
    city, state = _text(loc.get("city"), 80), _text(loc.get("state"), 20).upper()
    if not city:
        errors["location_city"] = "Enter the city or town."
    if not STATE_RE.match(state):
        errors["location_state"] = "Enter the 2-letter state."
    out["location_city"], out["location_state"] = city, state[:2]
    if mode == "cross_streets":
        one, two = _text(loc.get("street1"), 100), _text(loc.get("street2"), 100)
        if not one or not two:
            errors["location_streets"] = "Enter both streets."
        out["location_street1"], out["location_street2"] = one, two
        place = f"{one} & {two}"
    else:
        landmark = _text(loc.get("landmark"), 150)
        if not landmark:
            errors["location_landmark"] = "Enter the landmark."
        out["location_landmark"] = landmark
        place = landmark
    out["location_text"] = f"{place}, {city} {state}"[:200]
    out["geocode_status"] = "pending"
    # FR-115: the form looks the place up before sending and shows the pin. "found": the
    # reporter kept the geocoder's pin (approximate); "pinned": they moved it or tapped the
    # map (their point). Without one (offline, or nothing found), it's looked up after.
    point = loc.get("point") or {}
    if isinstance(point, dict) and point.get("how") in ("found", "pinned"):
        try:
            lat, lon = float(point.get("lat")), float(point.get("lon"))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except (TypeError, ValueError):
            return
        out["location"] = Point(lon, lat, srid=4326)
        if point["how"] == "found":
            out["location_source"], out["location_approximate"] = "geocoded", True
            out["geocode_status"] = "found"
        else:
            out["location_source"] = "map_tap"
            out["geocode_status"] = "not_needed"


def _time(data, errors, out, user, now):
    from . import config

    zone = data.get("time_zone") or ""
    if not timezones.valid(zone):
        zone = config.user_time_zone(user)
    out["observed_tz"] = zone
    raw = data.get("observed_local")
    try:
        local = datetime.strptime(str(raw or ""), "%Y-%m-%dT%H:%M")
    except ValueError:
        errors["observed_at"] = "Enter the date and time it happened."
        out["observed_at"] = None
        return
    observed = local.replace(tzinfo=ZoneInfo(zone))
    if observed > now + MAX_FUTURE:
        errors["observed_at"] = "That time is in the future."
    elif observed < now - MAX_AGE:
        errors["observed_at"] = "Reports must be from the last 48 hours."
    out["observed_at"] = observed.astimezone(ZoneInfo("UTC"))


def _observation(raw, category, errors):
    """One cleaned observation dict, or None (errors recorded under obs_<kind>)."""
    kind = raw.get("kind")
    key = f"obs_{kind}"
    obs = {
        "kind": kind,
        "value": None,
        "value2": None,
        "method": "",
        "beaufort": None,
        "detail": "",
        "qualifier": "",
        "description": _text(raw.get("description"), NOTES_MAX),
    }
    needs_text = O.KINDS[kind][2]
    if needs_text and not obs["description"]:
        errors[key] = "Describe it."
    try:
        if kind == "hail":
            if raw.get("method") == "chart":
                if raw.get("detail") not in O.HAIL_BY_CODE:
                    raise ValueError("Pick the hail size.")
                obs.update(method="chart", detail=raw["detail"])
                obs["value"] = O.HAIL_BY_CODE[raw["detail"]][1]
            else:
                value = _decimal(raw.get("value"), *O.HAIL_MEASURED)
                if value is None:
                    raise ValueError("Pick a size or enter the measured size.")
                obs.update(method="measured", value=value)
        elif kind in ("wind", "wind_nonsevere"):
            severe = kind == "wind"
            if raw.get("method") == "measured":
                low, high = (
                    (Decimal(O.SEVERE_WIND_MPH), Decimal(250))
                    if severe
                    else (Decimal(1), Decimal(O.SEVERE_WIND_MPH - 1))
                )
                value = _decimal(raw.get("value"), low, high)
                if value is None:
                    raise ValueError("Enter the measured speed.")
                if raw.get("qualifier") not in O.WIND_QUALIFIERS:
                    raise ValueError("Gust or sustained?")
                if raw.get("detail") not in O.WIND_DEVICES:
                    raise ValueError("What measured it?")
                obs.update(
                    method="measured", value=value, qualifier=raw["qualifier"], detail=raw["detail"]
                )
            else:
                allowed = O.BEAUFORT_SEVERE if severe else O.BEAUFORT_NONSEVERE
                try:
                    force = int(raw.get("beaufort"))
                except (TypeError, ValueError):
                    force = None
                if force not in allowed:
                    raise ValueError("Pick what the wind was doing.")
                obs.update(method="estimated", beaufort=force)
        elif kind == "flooding":
            if raw.get("detail") not in O.FLOOD_TYPES:
                raise ValueError("Pick the kind of flooding.")
            obs.update(detail=raw["detail"], value=_decimal(raw.get("value"), 0, 600))
        elif kind == "rain":
            obs["value"] = _decimal(raw.get("value"), 0, 50)
            if obs["value"] is not None and raw.get("detail") not in O.RAIN_PERIODS:
                raise ValueError("Over what period?")
            obs["detail"] = raw.get("detail") if obs["value"] is not None else ""
        elif kind == "snow":
            obs["value"] = _decimal(raw.get("value"), 0, 200)
            obs["value2"] = _decimal(raw.get("value2"), 0, 20)
        elif kind in ("sleet", "freezing_rain"):
            obs["value"] = _decimal(raw.get("value"), 0, 20)
        elif kind == "lightning":
            if raw.get("detail") not in O.LIGHTNING_FREQUENCY:
                raise ValueError("How often?")
            obs["detail"] = raw["detail"]
        elif kind == "temperature":
            obs["value"] = _decimal(raw.get("value"), -80, 140)
            if obs["value"] is None:
                raise ValueError("Enter the temperature.")
            if raw.get("value2") not in (None, ""):
                if raw.get("qualifier") not in O.TEMPERATURE_EXTRA:
                    raise ValueError("Heat index or wind chill?")
                obs.update(
                    value2=_decimal(raw.get("value2"), -100, 180), qualifier=raw["qualifier"]
                )
        elif kind == "fog":
            obs["value"] = _decimal(raw.get("value"), 0, 10)
        elif kind == "power_outage":
            if raw.get("detail") not in O.OUTAGE_EXTENT:
                raise ValueError("How widespread?")
            obs["detail"] = raw["detail"]
        elif kind == "road_blocked":
            if raw.get("detail") not in O.ROAD_CAUSES:
                raise ValueError("Blocked by what?")
            obs["detail"] = raw["detail"]
    except ValueError as exc:
        errors.setdefault(key, str(exc))
    return obs


def _what(data, errors, out):
    category = data.get("category")
    if category not in O.CATEGORIES:
        errors["category"] = "Choose Severe, Non-severe or Misc."
        return []
    out["category"] = category
    out["notes"] = _text(data.get("notes"), NOTES_MAX)
    raws = [r for r in (data.get("observations") or []) if isinstance(r, dict)]
    cleaned, seen = [], set()
    for raw in raws:
        kind = raw.get("kind")
        if kind not in O.KINDS or kind in seen:
            continue
        if O.KINDS[kind][0] != category:
            continue  # leftovers from another group: the form only sends one group
        seen.add(kind)
        cleaned.append(_observation(raw, category, errors))
    if not cleaned:
        errors["observations"] = "Tick at least one thing you saw."
    if len(seen & set(O.ROTATION_KINDS)) > 1:
        errors["obs_rotation"] = "Pick only one of tornado, funnel cloud or can't tell."
    return cleaned


def _casualties(data, category, errors):
    raw = data.get("casualties") or {}
    if category != "severe" or not raw:
        return None
    counts = {}
    for key in ("injuries", "fatalities"):
        value = raw.get(key)
        if value in (None, ""):
            counts[key] = 0
            continue
        try:
            counts[key] = int(value)
            if not 0 <= counts[key] <= 999:
                raise ValueError
        except (TypeError, ValueError):
            errors[f"casualties_{key}"] = "Enter a number (0 or more)."
            counts[key] = 0
    notes = _text(raw.get("notes"), NOTES_MAX)
    if not counts["injuries"] and not counts["fatalities"] and not notes:
        return None
    return {**counts, "notes": notes}


def clean_report(data, user=None, now=None):
    now = now or timezone.now()
    errors, out = {}, {}
    if not isinstance(data, dict):
        raise Invalid({"__all__": "Malformed report."})
    try:
        out["client_submission_id"] = uuid.UUID(str(data.get("client_id", "")))
    except ValueError:
        errors["__all__"] = "Missing report id; reload the page and try again."
    if data.get("acknowledged") is not True:
        errors["acknowledged"] = "Confirm the report is accurate to send it."
    _source(data, errors, out)
    _location(data, errors, out)
    _time(data, errors, out, user, now)
    observations = _what(data, errors, out)
    casualties = _casualties(data, out.get("category"), errors)
    photos = _photos(data, errors, out)

    out["alert"] = None
    alert_id = data.get("alert_id")
    if alert_id not in (None, ""):
        try:
            out["alert"] = Alert.objects.filter(pk=int(alert_id)).first()
        except (TypeError, ValueError):
            pass
    out["is_test"], out["test_of"] = False, ""
    if data.get("test_event") not in (None, "", False):
        out["is_test"], out["alert"] = True, None
        out["test_of"] = test_title(data["test_event"])
    if errors:
        raise Invalid(errors)
    return {
        "fields": out,
        "observations": observations,
        "casualties": casualties,
        "photos": photos,
    }


def _photos(data, errors, out):
    """Photo links and the photo answer (FR-56). Uploaded files come separately; `files` is
    how many the device is about to send, `remove` (editing) which uploads to drop."""
    from django.core.exceptions import ValidationError
    from django.core.validators import URLValidator

    from .photo_config import MAX_LINKS

    raw = data.get("photos")
    if raw is None:
        out["photo_status"] = ""
        return None  # not mentioned (an older page): leave the report's photos alone
    raw = raw if isinstance(raw, dict) else {}
    status = raw.get("status") or ""
    if status not in O.PHOTO_STATUSES:
        if status:
            errors["photos"] = "Pick one of the photo options."
        status = ""
    check = URLValidator(schemes=["http", "https"])
    urls = []
    for url in raw.get("urls") or []:
        url = _text(url, 500) if isinstance(url, str) else ""
        if not url or url in urls:
            continue
        try:
            check(url)
        except ValidationError:
            errors["photo_urls"] = "Each photo link should be a full web address (https://…)."
            continue
        urls.append(url)
    if len(urls) > MAX_LINKS:
        errors["photo_urls"] = f"Give up to {MAX_LINKS} photo links."
    try:
        files = max(0, min(int(raw.get("files") or 0), 50))
    except (TypeError, ValueError):
        files = 0
    remove = []
    for pk in raw.get("remove") or []:
        try:
            remove.append(int(pk))
        except (TypeError, ValueError):
            continue
    if urls or files:
        status = "attached"
    out["photo_status"] = status
    return {"links": urls, "files": files, "remove": remove}
