"""Rate limits per key (Config → API): requests a minute and a day, counted in Redis so all
the web workers share them. If Redis can't be reached the request goes through."""

import redis
from django.conf import settings
from django.utils import timezone


def check(key, cfg):
    """(allowed, headers): X-RateLimit-* for the response, Retry-After when refused."""
    now = timezone.now().timestamp()
    minute, day = int(now // 60), int(now // 86400)
    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=2)
        pipe = client.pipeline()
        m_key, d_key = f"sss:api:m:{key.pk}:{minute}", f"sss:api:d:{key.pk}:{day}"
        pipe.incr(m_key)
        pipe.expire(m_key, 90)
        pipe.incr(d_key)
        pipe.expire(d_key, 90000)
        per_minute, _, per_day, _ = pipe.execute()
    except redis.RedisError:
        return True, {}
    headers = {
        "X-RateLimit-Limit": str(cfg["per_minute"]),
        "X-RateLimit-Remaining": str(max(0, cfg["per_minute"] - per_minute)),
    }
    if cfg["per_day"]:
        headers["X-RateLimit-Day-Limit"] = str(cfg["per_day"])
        headers["X-RateLimit-Day-Remaining"] = str(max(0, cfg["per_day"] - per_day))
    if per_minute > cfg["per_minute"]:
        return False, {**headers, "Retry-After": str(60 - int(now) % 60)}
    if cfg["per_day"] and per_day > cfg["per_day"]:
        return False, {**headers, "Retry-After": str(86400 - int(now) % 86400)}
    return True, headers
