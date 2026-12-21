"""Repeaters' "last used" time (FR-62; owner decisions 2026-12-20): the newest of

- **net use**, recorded as it happens (apps.nets.service): a station checking in on the air
  to a net on the repeater (the net's repeaters: chosen at activation or moved to), or saying
  it's moving to its frequency (Off net frequency); check-ins by the net's link ("online")
  don't count; and
- **APRS**: a station near the repeater beaconing its frequency (radios that send the voice
  frequency they're tuned to, e.g. "146.940MHz T100 -060"). The monitor has its own database,
  so a job (Config → Polling, "repeater_use") asks its /v1/voice for beacons since the last
  run and matches them here. Config → APRS → Repeaters last used: on or off, mobile stations
  only or all, how near. A tone in the beacon must match the repeater's when both are known.

Stored on the repeater (``last_used_at``, ``_via``, ``_by``) and only ever moved forward, so
it outlives the monitor's retention and the nets' records.
"""

import logging
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from math import asin, cos, radians, sin, sqrt

from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from .models import Repeater

logger = logging.getLogger(__name__)

FREQ_TOLERANCE = Decimal("0.0011")  # MHz: beacons give 3 decimals (146.940), some 4
POLLED_KEY = "nets:repeater_use:polled_at"
FIRST_SINCE = timedelta(hours=24)  # the first run (or after the cache was emptied)
OVERLAP = timedelta(minutes=2)  # beacons written while the last run was asking


def _newer(best, candidate):
    return candidate if candidate and (best is None or candidate[0] > best[0]) else best


def record(repeaters, at, via, by):
    """Move these repeaters' last used forward to ``at`` (one UPDATE; older times are left
    alone). ``repeaters``: a queryset or a list of them."""
    ids = [r.pk for r in repeaters]
    if not ids:
        return 0
    return Repeater.objects.filter(
        Q(last_used_at__isnull=True) | Q(last_used_at__lt=at), pk__in=ids, is_active=True
    ).update(last_used_at=at, last_used_via=via, last_used_by=(by or "")[:150])


def on_frequency(mhz):
    """Active repeaters whose output is ``mhz``."""
    return list(
        Repeater.objects.filter(
            is_active=True,
            frequency_mhz__gte=mhz - FREQ_TOLERANCE,
            frequency_mhz__lte=mhz + FREQ_TOLERANCE,
        )
    )


def _freq(text):
    try:
        return Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        return None


def _digits(text):
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def tone_matches(repeater, tone):
    """False only when the beacon's tone and the repeater's are both known and differ.
    Beacons: "T100" / "C100" (CTCSS, whole hertz: T088 is 88.5), "D023" (DCS), "off"."""
    tone = (tone or "").upper()
    if not tone or tone == "OFF" or repeater.tone_type == "none":
        return True
    kind, value = tone[0], _digits(tone[1:])
    if value is None:
        return True
    if repeater.tone_type == "ctcss":
        return kind in "TC" and value == _digits(repeater.tone)
    return kind == "D" and value == _digits(repeater.tone)


def _at(text):
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def aprs_use(repeater, stations, km):
    """(at, "aprs", callsign) of the newest station in ``stations`` (the monitor's /v1/voice
    rows) on the repeater's frequency, within ``km`` of it, with a matching tone; or None."""
    best = None
    for s in stations:
        freq = _freq(s.get("freq"))
        at = _at(s.get("freq_at"))
        if freq is None or at is None or abs(freq - repeater.frequency_mhz) > FREQ_TOLERANCE:
            continue
        if not tone_matches(repeater, s.get("tone")):
            continue
        if repeater.location is not None:
            try:
                here = Point(float(s["lon"]), float(s["lat"]), srid=4326)
            except (KeyError, TypeError, ValueError):
                continue
            if not _within(repeater.location, here, km):
                continue
        best = _newer(best, (at, "aprs", str(s.get("callsign", ""))[:150]))
    return best


def _within(a, b, km):
    lat1, lon1, lat2, lon2 = map(radians, (a.y, a.x, b.y, b.x))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * asin(sqrt(h)) <= km


def voice_stations(cfg, since):
    """The monitor's stations that beaconed a voice frequency since ``since`` (a datetime),
    or None when APRS is off, not set up or unreachable."""
    from apps.aprs import client

    if not (cfg["enabled"] and cfg["repeater_use"] and client.configured()):
        return None
    kinds = "moving" if cfg["repeater_kinds"] == "moving" else "moving,fixed,other"
    minutes = max(1, int((timezone.now() - since).total_seconds() // 60) + 1)
    try:
        data = client.get("/v1/voice", {"since": minutes, "kinds": kinds}) or {}
    except client.MonitorUnavailable as exc:
        logger.info("Repeaters last used: %s", exc)
        return None
    return data.get("stations") or []


def update():
    """APRS: move repeaters' last used forward from beacons since the last run. Returns how
    many changed (net use is recorded as it happens)."""
    from apps.aprs import config as aprs_config

    cfg = aprs_config.get()
    now = timezone.now()
    last = cache.get(POLLED_KEY)
    since = max(last - OVERLAP, now - FIRST_SINCE) if last else now - FIRST_SINCE
    stations = voice_stations(cfg, since)
    if stations is None:
        return 0  # off or unreachable: the next run asks from the last good one
    cache.set(POLLED_KEY, now, timeout=None)
    if not stations:
        return 0
    changed = 0
    for r in Repeater.objects.filter(is_active=True):
        best = aprs_use(r, stations, cfg["repeater_km"])
        if best and record([r], *best):
            changed += 1
    return changed
