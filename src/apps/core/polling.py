"""Admin-editable poll intervals for the ingest feeds, applied without a redeploy.

Celery beat runs dispatch() every few seconds; it starts each feed's task when that feed's
interval has elapsed. An interval set in Config -> Polling (stored in core_site_setting as
"poll.<feed>") wins; otherwise the env default applies. Intervals are clamped to a per-feed
minimum (courtesy to NWS/SPC) and a maximum.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import redis
from django.conf import settings
from django.utils import timezone

from .models import SiteSetting

MAX_SECONDS = 3600
DISPATCH_EVERY_SECONDS = 5


@dataclass(frozen=True)
class Feed:
    key: str
    label: str
    task: str
    default_setting: str | None  # settings attribute holding the env default
    fixed_default: int
    minimum: int
    host: str | None = None  # upstream API it calls (None: internal only)
    maximum: int = MAX_SECONDS

    @property
    def default(self):
        if self.default_setting:
            return int(getattr(settings, self.default_setting, self.fixed_default))
        return self.fixed_default


NWS, SPC = "api.weather.gov", "www.spc.noaa.gov"
FEEDS = [
    Feed(
        "alerts", "NWS alerts", "apps.alerts.tasks.ingest_alerts", "NWS_POLL_SECONDS", 30, 15, NWS
    ),  # fmt: skip
    Feed(
        "expire",
        "Expiry check / closing retries (no outside API)",
        "apps.alerts.tasks.expire_alerts",
        None,
        60,
        30,
    ),  # fmt: skip
    Feed(
        "lsr",
        "Local Storm Reports",
        "apps.alerts.tasks.ingest_lsr",
        "LSR_POLL_SECONDS",
        120,
        60,
        NWS,
    ),  # fmt: skip
    Feed(
        "spc_outlooks",
        "SPC outlooks",
        "apps.alerts.tasks.ingest_spc_outlooks",
        "SPC_OUTLOOK_POLL_SECONDS",
        120,
        60,
        SPC,
    ),  # fmt: skip
    Feed(
        "spc_mds",
        "SPC Mesoscale Discussions",
        "apps.alerts.tasks.ingest_spc_mds",
        "SPC_MD_POLL_SECONDS",
        120,
        60,
        SPC,
    ),  # fmt: skip
    Feed(
        "text_products",
        "HWO / FTM / PNS text products",
        "apps.alerts.tasks.ingest_text_products",
        "TEXT_PRODUCT_POLL_SECONDS",
        900,
        300,
        NWS,
    ),  # fmt: skip
    Feed(
        "surface_obs",
        "Surface observations (ASOS/AWOS, for the map)",
        "apps.alerts.tasks.ingest_surface_obs",
        None,
        600,
        300,
        "mesonet.agron.iastate.edu",
    ),  # fmt: skip
    Feed(
        "river_gauges",
        "River gauges (National Water Prediction Service, for the map)",
        "apps.alerts.tasks.ingest_river_gauges",
        None,
        900,
        300,
        "api.water.noaa.gov",
    ),  # fmt: skip
    Feed(
        "nwr",
        "NOAA Weather Radio transmitters and county coverage (for the map)",
        "apps.alerts.tasks.ingest_nwr",
        None,
        86400,  # the list changes a few times a week (owner request 2026-12-26: daily)
        3600,
        "www.weather.gov",
        maximum=7 * 86400,
    ),  # fmt: skip
    Feed(
        "aprs",
        "APRS monitor sync (sends Config → APRS to the monitor, reads its status)",
        "apps.aprs.tasks.sync_monitor",
        None,
        300,
        60,
    ),  # fmt: skip
    Feed(
        "aprs_live",
        "APRS live locations (people using their APRS position as their live location)",
        "apps.aprs.tasks.follow_positions",
        None,
        20,
        15,
    ),  # fmt: skip
    Feed(
        "aprs_messages",
        "APRS messages and bulletins (and Mic-E emergencies to Slack)",
        "apps.aprs.tasks.poll_messages",
        None,
        30,
        15,
    ),  # fmt: skip
    Feed(
        "repeater_use",
        "Repeaters last used, from APRS beacons (net check-ins count at once)",
        "apps.nets.tasks.update_repeater_use",
        None,
        300,
        60,
    ),  # fmt: skip
    Feed(
        "placefiles",
        "Placefile refresh check (live placefile URLs, each at its own Refresh)",
        "apps.placefiles.tasks.refresh_placefiles",
        None,
        30,
        15,
    ),  # fmt: skip
]
FEEDS_BY_KEY = {feed.key: feed for feed in FEEDS}


def _clamp(feed, seconds):
    return max(feed.minimum, min(int(seconds), feed.maximum))


def _setting_key(feed_key):
    return f"poll.{feed_key}"


def overrides():
    """{feed key: seconds} set in the admin panel."""
    rows = SiteSetting.objects.filter(key__startswith="poll.").values_list("key", "value")
    return {key.removeprefix("poll."): value for key, value in rows if isinstance(value, int)}


def intervals():
    """{feed key: effective seconds}."""
    custom = overrides()
    return {f.key: _clamp(f, custom.get(f.key, f.default)) for f in FEEDS}


def set_interval(feed_key, seconds, user=None):
    feed = FEEDS_BY_KEY[feed_key]
    value = _clamp(feed, seconds)
    SiteSetting.objects.update_or_create(
        key=_setting_key(feed_key), defaults={"value": value, "updated_by": user}
    )
    return value


def reset_interval(feed_key):
    SiteSetting.objects.filter(key=_setting_key(feed_key)).delete()


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def last_runs():
    raw = _redis().hgetall("sss:poll:last")
    return {key: datetime.fromtimestamp(float(value), UTC) for key, value in raw.items()}


def _hosts(feed):
    """The hosts a feed may use. SPC's feeds can fall back to IEM (Config → Polling), so
    they wait only while every source they'd use is paused."""
    if feed.host == SPC:
        from apps.alerts import spc_source

        return spc_source.hosts()
    return [feed.host] if feed.host else []


def dispatch(now=None, send=None):
    """Start every feed whose interval has elapsed. Returns the feed keys started."""
    from spotter.celery import app

    send = send or (lambda task: app.send_task(task))
    now = now or timezone.now()
    client = _redis()
    started = []
    from apps.core import upstream

    for key, seconds in intervals().items():
        hosts = _hosts(FEEDS_BY_KEY[key])
        if hosts and all(upstream.cooldown_remaining(h) for h in hosts):
            continue  # rate-limited or refused: wait out the pause (runs as soon as it ends)
        last = client.hget("sss:poll:last", key)
        if last is not None and now.timestamp() - float(last) < seconds:
            continue
        client.hset("sss:poll:last", key, now.timestamp())
        send(FEEDS_BY_KEY[key].task)
        started.append(key)
    return started


def run_now(feed_key, now=None, send=None):
    """Config → Polling's "Fetch now": start a feed's task straight away (owner request
    2026-12-12), whatever its interval or a rate-limit pause says, and count it as this
    feed's last start so the regular poll doesn't start it again moments later. A feed
    fetched only while its map layer is in use (surface observations, river gauges) is
    marked in use first, so the run isn't skipped as idle."""
    from apps.alerts import conditions
    from spotter.celery import app

    feed = FEEDS_BY_KEY[feed_key]
    now = now or timezone.now()
    if feed_key in conditions.FEED_TASKS:
        conditions.mark_wanted(feed_key)
    _redis().hset("sss:poll:last", feed_key, now.timestamp())
    (send or (lambda task: app.send_task(task)))(feed.task)
    return feed
