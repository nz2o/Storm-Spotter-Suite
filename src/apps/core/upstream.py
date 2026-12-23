"""Upstream API health: per-host outcome counters, rate-limit detection and cooldowns.

Every call to an outside API records its outcome here (ok, not_modified, rate_limited,
blocked, server_error, client_error, timeout). An HTTP 429 also:
  - logs a warning,
  - starts a cooldown for that host (Retry-After, default 60 s, capped at 15 min) during
    which our clients don't call it and the poll dispatcher skips feeds that use it,
  - writes one Status -> Events entry per cooldown.
An HTTP 403 from a public data feed ("blocked": its CDN refusing this server's address,
which an over-eager client only prolongs) pauses that host the same way, for 30 minutes,
doubling with each block in a row up to 4 hours; a successful call resets the count.
Counters are per-minute buckets kept 2 h, so the Status page can show the last hour. Each
429 is also counted lastingly in core_rate_limit_hit (apps.core.limits) for the
"Rate limits hit" table. Redis problems never break a caller: monitoring just goes quiet.
"""

import logging
from datetime import UTC, datetime, timedelta

import redis
from django.conf import settings

logger = logging.getLogger(__name__)

OUTCOMES = (
    "ok", "not_modified", "rate_limited", "blocked", "server_error", "client_error", "timeout",
)  # fmt: skip
HOSTS = {
    "api.weather.gov": "NWS API",
    "www.spc.noaa.gov": "SPC",
    "mesonet.agron.iastate.edu": "IEM (radar)",
    "slack.com": "Slack",
    "data.fcc.gov": "FCC ULS files",
}
DEFAULT_COOLDOWN = 60
MAX_COOLDOWN = 900
BLOCK_COOLDOWN = 30 * 60  # first 403 block; doubles for each one in a row
MAX_BLOCK_COOLDOWN = 4 * 3600
BLOCK_STRIKES_TTL = 24 * 3600
BUCKET_TTL = 7200
SEEN_KEY = "sss:up:seen"  # other hosts called recently (geocoders, placefile servers, ...)


def _geocoder_hosts():
    from urllib.parse import urlsplit

    return {
        urlsplit(settings.GEOCODER_CENSUS_URL).hostname: "US Census geocoder",
        urlsplit(settings.GEOCODER_NOMINATIM_URL).hostname: "OpenStreetMap Nominatim",
    }


def label(host):
    return {**HOSTS, **_geocoder_hosts()}.get(host, host)


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=2, decode_responses=True)


def _bucket(host, when):
    return f"sss:up:{host}:{when:%Y%m%d%H%M}"


def outcome_for_status(status_code):
    if status_code == 304:
        return "not_modified"
    if status_code == 429:
        return "rate_limited"
    if status_code == 403:
        return "blocked"
    if status_code >= 500:
        return "server_error"
    if status_code >= 400:
        return "client_error"
    return "ok"


def parse_retry_after(value):
    try:
        return max(1, int(float(value)))
    except (TypeError, ValueError):
        return None


def record(host, outcome, retry_after=None, detail="", now=None):
    """Record one call's outcome. A rate_limited outcome starts a cooldown for the host."""
    now = now or datetime.now(UTC)
    if outcome == "rate_limited":
        from apps.core import limits

        limits.hit(
            "upstream", host, now=now,
            detail=(f"Retry-After {retry_after}s " if retry_after else "") + detail,
        )  # fmt: skip
    elif outcome == "blocked":
        from apps.core import limits

        limits.hit("upstream", host, now=now, detail=f"HTTP 403 (blocked) {detail}")
    try:
        client = _redis()
        key = _bucket(host, now)
        pipe = client.pipeline()
        pipe.hincrby(key, outcome, 1)
        pipe.expire(key, BUCKET_TTL)
        if host not in HOSTS:
            pipe.zadd(SEEN_KEY, {host: now.timestamp()})
            pipe.expire(SEEN_KEY, BUCKET_TTL)
        if outcome in ("ok", "not_modified"):
            pipe.delete(f"sss:up:strikes:{host}")
        pipe.execute()
        if outcome == "blocked":
            _blocked(client, host, detail, now)
            return
        if outcome != "rate_limited":
            return
        seconds = min(retry_after or DEFAULT_COOLDOWN, MAX_COOLDOWN)
        client.hset("sss:up:last429", host, now.isoformat())
        fresh = client.set(f"sss:up:cool:{host}", now.isoformat(), ex=seconds, nx=True)
        logger.warning(
            "%s rate-limited us (HTTP 429, Retry-After=%s) %s; cooling down %ss",
            host, retry_after, detail, seconds,
        )  # fmt: skip
        if fresh:
            from apps.core import status

            status.add_event(
                f"{label(host)} ({host}) rate-limited us (HTTP 429"
                + (f", Retry-After {retry_after}s" if retry_after else "")
                + f"); pausing calls to it for {seconds}s. {detail}".rstrip(),
                now=now,
            )
    except redis.RedisError:
        logger.info("Upstream monitor unavailable (Redis)")


def _blocked(client, host, detail, now):
    """A 403 block: pause calls to the host, longer each time in a row."""
    if client.exists(f"sss:up:cool:{host}"):
        return  # already paused (another call in the same poll)
    strikes = client.incr(f"sss:up:strikes:{host}")
    client.expire(f"sss:up:strikes:{host}", BLOCK_STRIKES_TTL)
    seconds = min(BLOCK_COOLDOWN * 2 ** (strikes - 1), MAX_BLOCK_COOLDOWN)
    client.set(f"sss:up:cool:{host}", now.isoformat(), ex=seconds)
    client.set(f"sss:up:why:{host}", "blocked", ex=seconds)
    client.hset("sss:up:last429", host, now.isoformat())
    from django.utils import timezone

    until = timezone.localtime(now + timedelta(seconds=seconds))
    logger.warning(
        "%s refused this server (HTTP 403) %s; pausing calls to it for %ss", host, detail, seconds
    )
    from apps.core import status

    status.add_event(
        f"{label(host)} ({host}) is refusing this server's address (HTTP 403, block {strikes} "
        f"in a row); pausing calls to it for {seconds // 60} min, until {until:%H:%M %Z}. "
        f"{detail}".rstrip(),
        now=now,
    )


def pause_reason(host):
    """ "blocked" (HTTP 403) or "rate_limited" (HTTP 429) while the host is paused, else ""."""
    try:
        client = _redis()
        if not client.exists(f"sss:up:cool:{host}"):
            return ""
        return client.get(f"sss:up:why:{host}") or "rate_limited"
    except redis.RedisError:
        return ""


def _when(text):
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def cooldown_remaining(host):
    """Seconds left in this host's rate-limit cooldown (0 if none)."""
    try:
        ttl = _redis().ttl(f"sss:up:cool:{host}")
    except redis.RedisError:
        return 0
    return max(ttl, 0)


def snapshot(now=None, minutes=60):
    """Per host (the known ones, plus any other called in the last `minutes`): counts over
    the last `minutes`, last 429, cooldown remaining."""
    now = now or datetime.now(UTC)
    try:
        client = _redis()
        last429 = client.hgetall("sss:up:last429")
        hosts = dict(HOSTS)
        geo = _geocoder_hosts()
        seen = client.zrangebyscore(
            SEEN_KEY, (now - timedelta(minutes=minutes)).timestamp(), "+inf"
        )
        for host in [*geo, *sorted(seen)]:
            if host and host not in hosts:
                hosts[host] = geo.get(host, host)
        rows = []
        for host, name in hosts.items():
            pipe = client.pipeline()
            for i in range(minutes):
                pipe.hgetall(_bucket(host, now - timedelta(minutes=i)))
            counts = dict.fromkeys(OUTCOMES, 0)
            for bucket in pipe.execute():
                for outcome, value in bucket.items():
                    counts[outcome] = counts.get(outcome, 0) + int(value)
            if host not in HOSTS and not geo.get(host) and not any(counts.values()):
                continue
            rows.append(
                {
                    "host": host,
                    "label": name,
                    "counts": counts,
                    "total": sum(counts.values()),
                    "last_rate_limited": _when(last429.get(host)),
                    "cooldown": max(client.ttl(f"sss:up:cool:{host}"), 0),
                    "blocked": client.get(f"sss:up:why:{host}") == "blocked",
                }
            )
        return rows
    except redis.RedisError:
        return []
