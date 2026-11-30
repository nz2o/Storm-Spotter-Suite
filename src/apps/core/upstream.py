"""Upstream API health: per-host outcome counters, rate-limit detection and cooldowns.

Every call to an outside API records its outcome here (ok, not_modified, rate_limited,
server_error, client_error, timeout). An HTTP 429 also:
  - logs a warning,
  - starts a cooldown for that host (Retry-After, default 60 s, capped at 15 min) during
    which our clients don't call it and the poll dispatcher skips feeds that use it,
  - writes one Status -> Events entry per cooldown.
Counters are per-minute buckets kept 2 h, so the Status page can show the last hour.
Redis problems never break a caller: monitoring just goes quiet.
"""

import logging
from datetime import UTC, datetime, timedelta

import redis
from django.conf import settings

logger = logging.getLogger(__name__)

OUTCOMES = ("ok", "not_modified", "rate_limited", "server_error", "client_error", "timeout")
HOSTS = {
    "api.weather.gov": "NWS API",
    "www.spc.noaa.gov": "SPC",
    "mesonet.agron.iastate.edu": "IEM (radar)",
    "slack.com": "Slack",
}
DEFAULT_COOLDOWN = 60
MAX_COOLDOWN = 900
BUCKET_TTL = 7200


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=2, decode_responses=True)


def _bucket(host, when):
    return f"sss:up:{host}:{when:%Y%m%d%H%M}"


def outcome_for_status(status_code):
    if status_code == 304:
        return "not_modified"
    if status_code == 429:
        return "rate_limited"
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
    try:
        client = _redis()
        key = _bucket(host, now)
        pipe = client.pipeline()
        pipe.hincrby(key, outcome, 1)
        pipe.expire(key, BUCKET_TTL)
        pipe.execute()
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
                f"{HOSTS.get(host, host)} ({host}) rate-limited us (HTTP 429"
                + (f", Retry-After {retry_after}s" if retry_after else "")
                + f"); pausing calls to it for {seconds}s. {detail}".rstrip(),
                now=now,
            )
    except redis.RedisError:
        logger.info("Upstream monitor unavailable (Redis)")


def cooldown_remaining(host):
    """Seconds left in this host's rate-limit cooldown (0 if none)."""
    try:
        ttl = _redis().ttl(f"sss:up:cool:{host}")
    except redis.RedisError:
        return 0
    return max(ttl, 0)


def snapshot(now=None, minutes=60):
    """Per known host: counts over the last `minutes`, last 429, cooldown remaining."""
    now = now or datetime.now(UTC)
    try:
        client = _redis()
        last429 = client.hgetall("sss:up:last429")
        rows = []
        for host, label in HOSTS.items():
            pipe = client.pipeline()
            for i in range(minutes):
                pipe.hgetall(_bucket(host, now - timedelta(minutes=i)))
            counts = dict.fromkeys(OUTCOMES, 0)
            for bucket in pipe.execute():
                for outcome, value in bucket.items():
                    counts[outcome] = counts.get(outcome, 0) + int(value)
            rows.append(
                {
                    "host": host,
                    "label": label,
                    "counts": counts,
                    "total": sum(counts.values()),
                    "last_rate_limited": last429.get(host),
                    "cooldown": max(client.ttl(f"sss:up:cool:{host}"), 0),
                }
            )
        return rows
    except redis.RedisError:
        return []
