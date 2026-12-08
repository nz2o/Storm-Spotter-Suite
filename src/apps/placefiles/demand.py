"""Which live placefiles anyone is looking at (owner request 2026-12-07): a URL placefile
is fetched only while someone has it switched on (or it's drawn on Slack maps).

Each time a map loads a placefile's data (only when it's ticked, then at each refresh)
mark() records it in Redis with an expiry of twice the placefile's refresh (at least five
minutes), so it goes idle shortly after the last viewer turns it off or leaves. If Redis
is unavailable, everything counts as wanted (polling as before) rather than going stale.
"""

import logging

import redis
from django.conf import settings

logger = logging.getLogger(__name__)
MIN_TTL = 300
FETCH_LOCK_SECONDS = 60


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def _key(pk):
    return f"sss:placefile:wanted:{pk}"


def mark(pk, refresh_seconds):
    try:
        _redis().set(_key(pk), "1", ex=max(MIN_TTL, 2 * int(refresh_seconds or 0)))
    except redis.RedisError:
        logger.info("Placefile demand not recorded (Redis)")


def wanted(pk):
    try:
        return bool(_redis().exists(_key(pk)))
    except redis.RedisError:
        return True


def claim_fetch(pk):
    """True for the one caller that should start an on-demand fetch now."""
    try:
        return bool(
            _redis().set(f"sss:placefile:fetching:{pk}", "1", nx=True, ex=FETCH_LOCK_SECONDS)
        )
    except redis.RedisError:
        return False
