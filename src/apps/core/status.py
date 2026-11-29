"""Small operational status store in Redis, shown on the admin Status page.

Feed status: last poll outcome per feed (alerts, lsr:BMX, hwo:BMX, ...).
Events: a short rolling log of notable things (downtime baselines, paused ingest).
Redis loss only loses this display state; nothing depends on it for correctness except
the downtime check, which treats "no record" as "no downtime".
"""

import json
from datetime import UTC, datetime

import redis
from django.conf import settings

_FEEDS = "sss:status:feeds"
_EVENTS = "sss:status:events"
_ALERTS_LAST_OK = "sss:status:alerts:last_ok"


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def set_feed(feed, ok, detail="", now=None):
    now = now or datetime.now(UTC)
    _redis().hset(_FEEDS, feed, json.dumps({"ok": ok, "at": now.isoformat(), "detail": detail}))


def feeds():
    raw = _redis().hgetall(_FEEDS)
    return {name: json.loads(value) for name, value in sorted(raw.items())}


def add_event(message, now=None):
    now = now or datetime.now(UTC)
    client = _redis()
    client.lpush(_EVENTS, json.dumps({"at": now.isoformat(), "message": message}))
    client.ltrim(_EVENTS, 0, 49)


def events():
    return [json.loads(item) for item in _redis().lrange(_EVENTS, 0, 49)]


def alerts_last_ok():
    value = _redis().get(_ALERTS_LAST_OK)
    return datetime.fromisoformat(value) if value else None


def set_alerts_last_ok(when):
    _redis().set(_ALERTS_LAST_OK, when.isoformat())
