"""APRS as live location (FR-174; owner decision 2026-12-14).

People who turn on "Use my APRS position as my live location" (Profile → Location tracking)
are followed by their own callsign, with the SSIDs they chose or any SSID. The list goes to
the monitor with the site's settings (apps.aprs.sync), and the monitor always keeps those
stations' last positions inside our area. Every 20 s (Config → Polling, "aprs_live") the
worker asks the monitor for them and records each person's newest position into their live
dot and location history (apps.accounts.presence.record_aprs), signed in or not.

Which position: positions heard on RF are preferred (an RF one from up to 2 minutes before a
newer internet-only one wins); Config → APRS can ignore internet-only positions altogether.
Positions made deliberately vague (APRS position ambiguity of 10 minutes or more) aren't used.
"""

import logging
from datetime import datetime, timedelta

from apps.aprsmon.follow import Matcher

from . import client, config

logger = logging.getLogger(__name__)

SINCE_MINUTES = 15
RF_PREFERRED = timedelta(minutes=2)
# How far off an ambiguous position can be (1: a tenth of a minute, 2: a minute of latitude).
AMBIGUITY_M = {0: None, 1: 185, 2: 1852}


def followers():
    """{user: [followed callsigns]} for approved, active people who asked."""
    from apps.accounts.models import User, UserPresence
    from apps.accounts.presence import aprs_calls

    rows = UserPresence.objects.filter(
        aprs_live=True,
        user__is_active=True,
        user__approval_status=User.Approval.APPROVED,
        user__callsign__isnull=False,
    ).select_related("user")
    out = {}
    for presence in rows:
        calls = aprs_calls(presence.user, presence)
        if calls:
            out[presence.user] = calls
    return out


def follow_list(cfg=None):
    """What the monitor is asked to follow (sent with the settings)."""
    cfg = cfg or config.get()
    if not cfg["enabled"]:
        return []
    return sorted({call for calls in followers().values() for call in calls})


def _heard(station):
    try:
        return datetime.fromisoformat(station["last_heard"])
    except (KeyError, TypeError, ValueError):
        return None


def pick(stations, rf_only=False):
    """The one position to use from a person's stations (several SSIDs can be on air)."""
    usable = [
        s
        for s in stations
        if s.get("ambiguity", 0) in AMBIGUITY_M
        and _heard(s) is not None
        and (s.get("via_rf") or not rf_only)
    ]
    if not usable:
        return None
    newest = max(usable, key=_heard)
    rf = [s for s in usable if s.get("via_rf") and _heard(newest) - _heard(s) <= RF_PREFERRED]
    return max(rf, key=_heard) if rf else newest


def poll():
    """Record the newest APRS position of everyone followed. Returns how many were recorded."""
    from apps.accounts.presence import record_aprs

    cfg = config.get()
    if not cfg["enabled"] or not client.configured():
        return 0
    people = followers()
    if not people:
        return 0
    try:
        data = client.get("/v1/followed", {"since": SINCE_MINUTES}) or {}
    except client.MonitorUnavailable as exc:
        logger.info("APRS live locations: %s", exc)
        return 0
    stations = data.get("stations") or []
    recorded = 0
    for user, calls in people.items():
        match = Matcher(calls)
        best = pick([s for s in stations if match.matches(s.get("callsign"))],
                    cfg["live_rf_only"])  # fmt: skip
        if best and record_aprs(
            user, best["lat"], best["lon"], _heard(best), AMBIGUITY_M[best.get("ambiguity", 0)]
        ):
            recorded += 1
    return recorded
