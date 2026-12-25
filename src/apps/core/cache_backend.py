"""Django's cache in Redis, shared by every process (web workers, admin, Celery), and never
the reason a page fails: if Redis can't be reached, reads miss and writes are skipped, as
the app's own Redis helpers do (apps.core.cache). Sign-in still works with Redis down; its
rate limits just don't count until Redis is back.
"""

import logging
import time

import redis
from django.core.cache.backends.redis import RedisCache

logger = logging.getLogger(__name__)
_last_warning = [0.0]


def _warn(exc):
    now = time.monotonic()
    if now - _last_warning[0] > 60:  # once a minute at most
        _last_warning[0] = now
        logger.warning("Cache (Redis) unavailable, carrying on without it: %s", exc)


class TolerantRedisCache(RedisCache):
    def get(self, key, default=None, version=None):
        try:
            return super().get(key, default, version)
        except redis.RedisError as exc:
            _warn(exc)
            return default

    def get_many(self, keys, version=None):
        try:
            return super().get_many(keys, version)
        except redis.RedisError as exc:
            _warn(exc)
            return {}

    def has_key(self, key, version=None):
        try:
            return super().has_key(key, version)
        except redis.RedisError as exc:
            _warn(exc)
            return False

    def add(self, key, value, timeout=None, version=None):
        """True (go ahead) when Redis is down: callers use add() as "first time?", and
        doing a thing again beats never doing it."""
        try:
            return super().add(key, value, timeout, version)
        except redis.RedisError as exc:
            _warn(exc)
            return True

    def get_or_set(self, key, default, timeout=None, version=None):
        try:
            return super().get_or_set(key, default, timeout, version)
        except redis.RedisError as exc:
            _warn(exc)
            return default() if callable(default) else default

    def incr(self, key, delta=1, version=None):
        try:
            return super().incr(key, delta, version)
        except redis.RedisError as exc:
            _warn(exc)
            raise ValueError(f"Key '{key}' not found (cache unavailable).") from exc


def _quiet(name, fallback=None):
    def method(self, *args, **kwargs):
        try:
            return getattr(RedisCache, name)(self, *args, **kwargs)
        except redis.RedisError as exc:
            _warn(exc)
            return fallback

    method.__name__ = name
    return method


for _name, _fallback in (
    ("set", None), ("set_many", []), ("delete", False), ("delete_many", None),
    ("touch", False), ("clear", None),
):  # fmt: skip
    setattr(TolerantRedisCache, _name, _quiet(_name, _fallback))
