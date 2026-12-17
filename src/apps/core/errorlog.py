"""Recent warnings and errors from every service, shown on the admin Status page.

A logging handler on each service (web, admin, worker, beat, nwws; Gunicorn's own log too,
see spotter/gunicorn_conf.py) keeps the newest
records in one Redis list, so an administrator can see what went wrong without shell
access to the host or the Docker socket. Secrets are masked before anything is stored.

It never gets in the way of the service that logs: Redis being slow or down only loses
these records (the handler backs off for a while), and the console output is unchanged.
"""

import json
import logging
import os
import re
import sys
import time
import traceback
from datetime import UTC, datetime

KEY = "sss:errorlog"
MESSAGE_MAX = 2000
TRACE_MAX = 8000
BACKOFF_SECONDS = 30

# Loggers never stored: this module's own failures and the Redis client (recursion).
_SKIP = ("apps.core.errorlog", "redis")
# Request loggers log every 404 and 403 as a warning: only server errors are kept from them.
_REQUEST_LOGGERS = ("django.request", "django.server")

_SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|DSN", re.I)
_PATTERNS = [
    # user:password@ in URLs (database, Redis, SMTP)
    (re.compile(r"(?<=://)([^/\s:@]+):([^/\s@]+)@"), r"\1:***@"),
    # Slack tokens and webhook paths
    (re.compile(r"xox[abposr]-[A-Za-z0-9-]+"), "xox*-***"),
    (re.compile(r"(hooks\.slack\.com/services/)[A-Za-z0-9/]+"), r"\1***"),
    # Authorization headers
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    # key=value and "key": "value" pairs whose name says secret
    (
        re.compile(
            r"(?i)([\"']?\b[\w-]*(?:password|passwd|secret|token|api[_-]?key|passcode)[\w-]*"
            r"[\"']?\s*[:=]\s*[\"']?)([^\s\"',&}]+)"
        ),
        r"\1***",
    ),
]


def service_name():
    """The compose role (entrypoint sets SSS_SERVICE), else a guess from the command."""
    name = os.environ.get("SSS_SERVICE")
    if name:
        return name
    argv = " ".join(sys.argv)
    for role in ("worker", "beat"):
        if "celery" in argv and role in argv:
            return role
    if "nwws_listen" in argv:
        return "nwws"
    if "gunicorn" in argv:
        settings_module = os.environ.get("DJANGO_SETTINGS_MODULE", "")
        return "admin" if settings_module.endswith(".admin") else "web"
    return "manage"


def _secret_values():
    """Values of environment variables whose names say they hold a secret."""
    values = []
    for name, value in os.environ.items():
        if _SECRET_NAME.search(name) and value and len(value) >= 8:
            values.append(value)
    try:
        from django.conf import settings

        for name in ("SECRET_KEY", "FIELD_ENCRYPTION_KEY", "APRS_MONITOR_KEY"):
            value = getattr(settings, name, "") or ""
            if isinstance(value, str) and len(value) >= 8:
                values.append(value)
    except Exception:  # noqa: S110 - settings not ready: the env values are enough
        pass
    return sorted(set(values), key=len, reverse=True)


def mask(text):
    """Text with known secret values and secret-looking patterns replaced by ***."""
    if not text:
        return ""
    for value in _secret_values():
        text = text.replace(value, "***")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _clip(text, limit):
    return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more chars)"


def fingerprint(entry):
    return (entry.get("service"), entry.get("logger"), entry.get("message", "").split("\n")[0])


class RedisHandler(logging.Handler):
    """Keeps WARNING and above in Redis for the Status page. Never raises."""

    def __init__(self, level=logging.WARNING):
        super().__init__(level)
        self._client = None
        self._pid = None
        self._down_until = 0.0

    def _redis(self):
        if self._client is None or self._pid != os.getpid():
            import redis
            from django.conf import settings

            self._client = redis.Redis.from_url(
                settings.REDIS_URL,
                socket_timeout=1,
                socket_connect_timeout=1,
                decode_responses=True,
            )
            self._pid = os.getpid()
        return self._client

    def wanted(self, record):
        if record.levelno < self.level or record.name.startswith(_SKIP):
            return False
        if record.name.startswith(_REQUEST_LOGGERS) and record.levelno < logging.ERROR:
            return False
        try:
            from django.conf import settings

            return getattr(settings, "ERRORLOG_ENABLED", True)
        except Exception:
            return False

    def entry(self, record):
        trace = ""
        if record.exc_info and record.exc_info[0] is not None:
            trace = "".join(traceback.format_exception(*record.exc_info))
        elif record.stack_info:
            trace = record.stack_info
        return {
            "at": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "first": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "service": service_name(),
            "logger": record.name,
            "message": _clip(mask(record.getMessage()), MESSAGE_MAX),
            "trace": _clip(mask(trace), TRACE_MAX),
            "count": 1,
        }

    def emit(self, record):
        if time.monotonic() < self._down_until or not self.wanted(record):
            return
        try:
            store(self._redis(), self.entry(record))
        except Exception:
            # Redis slow or down: lose these records for a while rather than slow the service.
            self._down_until = time.monotonic() + BACKOFF_SECONDS


def _keep():
    from django.conf import settings

    return int(getattr(settings, "ERRORLOG_KEEP", 500))


def store(client, entry):
    """Add one entry; a repeat of the newest entry only bumps its count and time."""
    head = client.lindex(KEY, 0)
    if head:
        try:
            newest = json.loads(head)
        except ValueError:
            newest = None
        if newest and fingerprint(newest) == fingerprint(entry):
            newest["count"] = int(newest.get("count", 1)) + 1
            newest["at"] = entry["at"]
            newest["level"] = entry["level"]
            if entry["trace"]:
                newest["trace"] = entry["trace"]
            client.lset(KEY, 0, json.dumps(newest))
            return
    client.lpush(KEY, json.dumps(entry))
    client.ltrim(KEY, 0, _keep() - 1)


def _client():
    import redis
    from django.conf import settings

    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def entries(level="", service="", client=None):
    """Newest first, optionally only errors (ERROR and CRITICAL) or one service."""
    rows = []
    for raw in (client or _client()).lrange(KEY, 0, -1):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if level == "error" and row.get("level") not in ("ERROR", "CRITICAL"):
            continue
        if service and row.get("service") != service:
            continue
        rows.append(row)
    return rows


def services(client=None):
    names = set()
    for raw in (client or _client()).lrange(KEY, 0, -1):
        try:
            names.add(json.loads(raw).get("service") or "")
        except ValueError:
            continue
    return sorted(n for n in names if n)


def clear(client=None):
    (client or _client()).delete(KEY)


_handler = None


def attach(logger=None):
    """Add the handler to a logger (default root) once, e.g. after Celery resets logging."""
    global _handler
    if _handler is None:
        _handler = RedisHandler()
    logger = logger or logging.getLogger()
    if not any(isinstance(h, RedisHandler) for h in logger.handlers):
        logger.addHandler(_handler)
