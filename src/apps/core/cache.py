"""Tiny JSON cache in Redis for slow-changing upstream data (radar sites, forecasts, ...)."""

import json
import logging

import redis
from django.conf import settings

logger = logging.getLogger(__name__)


def cached_json(key, ttl_seconds, produce):
    """Return the cached value for key, or produce() it and cache it for ttl_seconds.

    A Redis problem never breaks the caller: it just means no caching. A None result is
    not cached, so a transient upstream failure is retried next time.
    """
    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)
        hit = client.get(f"sss:cache:{key}")
        if hit is not None:
            return json.loads(hit)
    except redis.RedisError:
        logger.info("Cache unavailable for %s", key)
        client = None
    value = produce()
    if value is not None and client is not None:
        try:
            client.setex(f"sss:cache:{key}", ttl_seconds, json.dumps(value))
        except redis.RedisError:
            pass
    return value


def cached_bytes(key, ttl_seconds, produce):
    """Like cached_json for binary values (rendered images)."""
    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3)
        hit = client.get(f"sss:cache:{key}")
        if hit is not None:
            return hit
    except redis.RedisError:
        logger.info("Cache unavailable for %s", key)
        client = None
    value = produce()
    if value is not None and client is not None:
        try:
            client.setex(f"sss:cache:{key}", ttl_seconds, value)
        except redis.RedisError:
            pass
    return value
