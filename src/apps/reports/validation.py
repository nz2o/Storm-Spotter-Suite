"""Validate a spotter report payload from the report page (JSON, FR-131/132)."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.alerts.models import Alert

from .models import HazardType, SpotterReport

MAX_AGE = timedelta(hours=48)
MAX_FUTURE = timedelta(minutes=10)
# Plausible magnitude ranges by unit.
MAGNITUDE_RANGE = {"in": (Decimal("0.25"), Decimal("10")), "mph": (Decimal("0"), Decimal("300"))}
CALLSIGN_MAX, TEXT_MAX, NOTES_MAX = 10, 200, 4000


class Invalid(Exception):
    def __init__(self, errors):
        super().__init__("invalid report")
        self.errors = errors


def _parse_time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)  # the form is in UTC
    return when


def test_title(event_type_id):
    """What a test report was filed from, e.g. "Tornado Warning (test)"."""
    from apps.alerts.models import EventType

    try:
        event_type = EventType.objects.filter(pk=int(event_type_id)).first()
    except (TypeError, ValueError):
        event_type = None
    return f"{event_type.name} (test)" if event_type else "Test alert"


def clean_report(data, now=None):
    """Return a dict of model field values, or raise Invalid({field: message})."""
    now = now or timezone.now()
    errors, out = {}, {}
    if not isinstance(data, dict):
        raise Invalid({"__all__": "Malformed report."})

    try:
        out["client_submission_id"] = uuid.UUID(str(data.get("client_id", "")))
    except ValueError:
        errors["__all__"] = "Missing report id; reload the page and try again."

    hazard = HazardType.objects.filter(code=data.get("hazard") or "", is_active=True).first()
    if hazard is None:
        errors["hazard"] = "Pick what you saw."
    out["hazard"] = hazard

    out["magnitude"] = None
    raw_mag = data.get("magnitude")
    if hazard is not None and hazard.magnitude_label and raw_mag not in (None, ""):
        try:
            magnitude = Decimal(str(raw_mag))
        except InvalidOperation:
            errors["magnitude"] = "Enter a number."
        else:
            low, high = MAGNITUDE_RANGE.get(hazard.magnitude_unit, (Decimal(0), Decimal(9999)))
            if not (low <= magnitude <= high):
                errors["magnitude"] = f"Between {low} and {high} {hazard.magnitude_unit}."
            else:
                out["magnitude"] = magnitude.quantize(Decimal("0.01"))

    try:
        lat, lon = float(data.get("lat")), float(data.get("lon"))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
        out["location"] = Point(lon, lat, srid=4326)
    except (TypeError, ValueError):
        errors["location"] = "Set the location: use your location or tap the map."
    source = data.get("location_source")
    out["location_source"] = (
        source
        if source in SpotterReport.LocationSource.values
        else SpotterReport.LocationSource.MAP_TAP
    )
    try:
        accuracy = data.get("accuracy_m")
        out["location_accuracy_m"] = (
            None if accuracy in (None, "") else max(0, min(int(float(accuracy)), 100000))
        )
    except (TypeError, ValueError):
        out["location_accuracy_m"] = None

    observed = _parse_time(data.get("observed_at"))
    if observed is None:
        errors["observed_at"] = "Enter the time you saw it (UTC)."
    elif observed > now + MAX_FUTURE:
        errors["observed_at"] = "That time is in the future (times are UTC)."
    elif observed < now - MAX_AGE:
        errors["observed_at"] = "Reports must be from the last 48 hours."
    out["observed_at"] = observed

    out["reporter_callsign"] = str(data.get("callsign") or "").strip().upper()[:CALLSIGN_MAX]
    out["location_text"] = str(data.get("location_text") or "").strip()[:TEXT_MAX]
    out["notes"] = str(data.get("notes") or "").strip()[:NOTES_MAX]

    alert_id = data.get("alert_id")
    out["alert"] = None
    if alert_id not in (None, ""):
        try:
            out["alert"] = Alert.objects.filter(pk=int(alert_id)).first()
        except (TypeError, ValueError):
            pass

    # From a TEST alert post's report link: an event type id; the report is marked a test.
    out["is_test"], out["test_of"] = False, ""
    test_event = data.get("test_event")
    if test_event not in (None, "", False):
        out["is_test"] = True
        out["alert"] = None
        out["test_of"] = test_title(test_event)

    if errors:
        raise Invalid(errors)
    return out
