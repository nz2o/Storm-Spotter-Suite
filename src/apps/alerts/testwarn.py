"""Test warnings (owner request 2026-12-19): an administrator draws a pretend warning of any
type around any spot, to check My Alerts, the lists of who's inside, pop-up notices and Slack
direct messages without waiting for real weather.

A test warning is a real Alert row marked is_test, so everything that shows alerts can show
it, but Alert.objects leaves it out: it never reaches history, statistics, playback or the
relay. It's seen by the administrator who made it, or by every signed-in person when they
chose "everyone"; never by people who aren't signed in. It's marked TEST wherever it shows,
and direct messages about it say TEST. Posting it to the Slack alert channel is a separate
choice, sent once as a marked test message.
"""

import math
import re
import uuid
from datetime import timedelta

from django.contrib.gis.geos import MultiPolygon, Polygon
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Alert, AlertVersion, EventType

RADIUS_CHOICES = {5: "5 km", 10: "10 km", 20: "20 km", 40: "40 km"}
MINUTES_CHOICES = {15: "15 minutes", 30: "30 minutes", 60: "1 hour", 120: "2 hours"}
TAG = "TEST"
_LATLON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*$")


class TestWarningError(Exception):
    """A test warning can't be made (a place we can't find, say). The message is for the
    administrator."""


def visible_q(user):
    """Alerts this person may see: every real one, their own tests, and (signed in) tests
    shared with everyone."""
    q = Q(is_test=False)
    if user is not None and getattr(user, "is_authenticated", False):
        q |= Q(is_test=True, test_public=True) | Q(is_test=True, test_by=user)
    return q


def can_see(alert, user):
    if not alert.is_test:
        return True
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    return alert.test_public or alert.test_by_id == user.pk


def resolve(where):
    """(lat, lon, label) for "lat, lon", a member's callsign or username (where My Alerts
    thinks they are) or an address."""
    from apps.accounts.models import User

    text = (where or "").strip()
    if not text:
        raise TestWarningError("Say where: a latitude and longitude, a callsign or an address.")
    m = _LATLON.match(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise TestWarningError("That latitude and longitude isn't on the map.")
        return lat, lon, f"{lat:.4f}, {lon:.4f}"
    if " " not in text:
        member = (
            User.objects.filter(
                Q(callsign__iexact=text) | Q(gmrs_callsign__iexact=text)
                | Q(username__iexact=text)
            ).first()
        )  # fmt: skip
        if member is not None:
            from apps.whereabouts import mine

            spot = mine.my_position(member)
            if spot is None:
                raise TestWarningError(f"We don't know where {text} is.")
            return spot["lat"], spot["lon"], f"{text} ({spot['label']})"
    from apps.reports import geocode

    found = geocode.lookup([text], remember=False)
    if not found:
        raise TestWarningError(f"Couldn't find {text!r}.")
    return found[0], found[1], text


def polygon(lat, lon, radius_km):
    """A storm-shaped (slightly lopsided) octagon about radius_km across each way."""
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.05))
    stretch = (1.0, 0.85, 1.25, 0.9, 1.0, 0.85, 1.3, 0.9)  # longer to the NE, like a storm
    ring = [
        (lon + dlon * s * math.cos(math.radians(a)), lat + dlat * s * math.sin(math.radians(a)))
        for a, s in zip(range(0, 360, 45), stretch, strict=True)
    ]
    ring.append(ring[0])
    return MultiPolygon(Polygon(ring), srid=4326)


MAX_CORNERS = 60
MAX_AREA_KM2 = 100_000


def drawn(corners):
    """A MultiPolygon from corners clicked on the map ([[lat, lon], ...]), or an error."""
    try:
        ring = [(float(lon), float(lat)) for lat, lon in corners]
    except (TypeError, ValueError) as exc:
        raise TestWarningError("That shape couldn't be read; draw it again.") from exc
    if len(ring) < 3:
        raise TestWarningError("A drawn area needs at least three corners.")
    if len(ring) > MAX_CORNERS:
        raise TestWarningError(f"Keep it to {MAX_CORNERS} corners or fewer.")
    if any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in ring):
        raise TestWarningError("That shape isn't on the map.")
    shape = Polygon([*ring, ring[0]], srid=4326)
    if not shape.valid:
        shape = shape.buffer(0)  # a bow-tie (edges crossing): use what it encloses
    if shape.empty or shape.geom_type not in ("Polygon", "MultiPolygon"):
        raise TestWarningError("That shape has no area; draw it again.")
    area = shape.transform(5070, clone=True).area / 1e6  # CONUS Albers, km²
    if area > MAX_AREA_KM2:
        raise TestWarningError(f"That's {area:,.0f} km²; keep it under {MAX_AREA_KM2:,} km².")
    return shape if shape.geom_type == "MultiPolygon" else MultiPolygon(shape, srid=4326)


def create(event_type, lat, lon, label, by, radius_km=10, minutes=30, public=False, now=None,
           geom=None):  # fmt: skip
    """geom: a drawn MultiPolygon (see drawn); otherwise a storm shape radius_km around
    lat, lon."""
    now = now or timezone.now()
    ends = now + timedelta(minutes=minutes)
    geom = geom or polygon(lat, lon, radius_km)
    headline = f"{TAG} {event_type.name} near {label} — not a real warning"
    who = by.get_username()
    with transaction.atomic():
        alert = Alert.with_tests.create(
            event_key=f"TEST.{uuid.uuid4().hex[:16]}", event_type=event_type, office=None,
            headline=headline, area_desc=f"around {label}", geom=geom,
            first_sent_at=now, last_sent_at=now, expires_at=ends, ends_at=ends,
            is_test=True, test_public=public, test_by=by,
        )  # fmt: skip
        version = AlertVersion.objects.create(
            alert=alert, sent_at=now, cap_id=f"urn:test:{alert.event_key}",
            message_type=AlertVersion.MessageType.ALERT, effective_at=now, expires_at=ends,
            ends_at=ends, severity="Severe", certainty="Observed", urgency="Immediate",
            headline=headline.upper(), area_desc=alert.area_desc, geom=geom,
            description=f"This is a test {event_type.name} made by {who} in Storm Spotter "
            "Suite. No hazard is occurring.",
            instruction="This is only a test. No action is needed.",
            content_sha256="test", received_at=now,
            raw={"geometry": {"type": "Polygon"}, "properties": {"test": True}},
        )  # fmt: skip
        alert.latest_version = version
        alert.save(update_fields=["latest_version"])
    return alert


def active_shapes(now=None):
    """Active test warnings for the console map: [{id, name, color, rings}]."""
    now = now or timezone.now()
    rows = Alert.with_tests.filter(is_test=True, status=Alert.Status.ACTIVE, ends_at__gt=now)
    return [
        {"id": a.pk, "name": a.event_type.name, "color": a.event_type.color_hex or "#ff4040",
         "rings": [[[y, x] for x, y in poly[0].coords] for poly in a.geom]}
        for a in rows.select_related("event_type") if a.geom
    ]  # fmt: skip


def end(alert, now=None):
    if alert.is_test and alert.status == Alert.Status.ACTIVE:
        alert.status = Alert.Status.CANCELLED
        alert.ends_at = now or timezone.now()
        alert.save(update_fields=["status", "ends_at"])


def recent(limit=20):
    return list(
        Alert.with_tests.filter(is_test=True)
        .select_related("event_type", "test_by")
        .order_by("-first_sent_at")[:limit]
    )


def event_types():
    """Warnings first (the usual reason to test), then the rest, by priority."""
    return EventType.objects.filter(is_active=True).order_by("priority", "name")
