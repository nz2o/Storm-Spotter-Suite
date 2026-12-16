"""Possible power-outage and coverage signs in the app (FR-179): the map layer's data, the
Slack post, and the Status line. The monitor works them out (apps.aprsmon.power); every few
minutes the worker reads them (from the APRS messages poll) and:

- posts each new **possible outage** (a cluster of stations gone silent) and each **iGate
  gone silent** once to Config → APRS → Power and coverage → Slack channel (again after 6
  hours if it's still there);
- sets Status → *aprs_coverage*: "our APRS feed has a problem" when stations stopped
  everywhere at once (then no outages are reported, since it's us, not them).
"""

import logging

import redis
from django.conf import settings

from apps.core import status

from . import client, config

logger = logging.getLogger(__name__)

FEED = "aprs_coverage"
CHECK_KEY = "sss:aprs:power:checked"
CHECK_EVERY = 120
POSTED_KEY = "sss:aprs:power:posted:{}"
POST_AGAIN = 6 * 3600


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def signals():
    """The monitor's signs for this site, or None if it can't be reached."""
    try:
        return (client.get("/v1/power") or {}).get("signals", [])
    except client.MonitorUnavailable:
        return None


def _key(sig):
    if sig["kind"] == "outage":
        return "outage:" + ",".join(sig.get("detail", {}).get("silent", []))
    return f"{sig['kind']}:{sig.get('callsign', '')}"


def slack_text(sig):
    from .messages import _esc

    d = sig.get("detail") or {}
    where = f"{sig.get('lat')}, {sig.get('lon')}"
    if sig["kind"] == "outage":
        calls = ", ".join(d.get("silent", [])[:8])
        return (
            f"🔌 Possible power outage near {where}: {len(d.get('silent', []))} APRS stations "
            f"went silent ({_esc(calls)}); {d.get('heard_pct', 0)}% of the usual stations "
            "there heard in the last 30 min. _(via APRS; possible, not confirmed)_"
        )
    return (
        f"📡 APRS iGate {_esc(sig.get('callsign', ''))} went silent near {where}: "
        f"{d.get('rf_stations', 0)} RF stations it passed on may have lost coverage. "
        "_(via APRS; possible, not confirmed)_"
    )


def check(force=False):
    """Read the signs (at most every 2 minutes), post new ones to Slack, set Status. Returns
    how many were posted."""
    cfg = config.get()
    if not cfg["enabled"] or not client.configured():
        return 0
    r = _redis()
    if not force and not r.set(CHECK_KEY, "1", nx=True, ex=CHECK_EVERY):
        return 0
    found = signals()
    if found is None:
        return 0
    problem = next((s for s in found if s["kind"] == "feed_problem"), None)
    if problem:
        d = problem.get("detail") or {}
        detail = (
            f"Our APRS feed has a problem: {d.get('heard', 0)} of {d.get('usual', 0)} usual "
            "stations heard in 30 min"
        )
        status.set_feed(FEED, False, detail)
        return 0
    silent = sum(1 for s in found if s["kind"] == "silent")
    outages = sum(1 for s in found if s["kind"] == "outage")
    status.set_feed(FEED, True, f"{outages} possible outage(s), {silent} station(s) silent")
    channel = cfg["power"]["slack_channel"]
    if not channel:
        return 0
    from .messages import _bot, _send

    bot = None
    posted = 0
    for sig in found:
        if sig["kind"] not in ("outage", "igate_silent"):
            continue
        if not r.set(POSTED_KEY.format(_key(sig)), "1", nx=True, ex=POST_AGAIN):
            continue
        bot = bot or _bot()
        if bot is None:
            return posted
        _send(bot, channel, slack_text(sig))
        posted += 1
    return posted
