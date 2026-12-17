"""Status → Errors & warnings: recent warnings and errors from every service."""

import logging

import pytest

from apps.core import errorlog

ADMIN_URLS = pytest.mark.urls("spotter.urls_admin")


class FakeRedis:
    def __init__(self):
        self.items = []

    def lindex(self, key, index):
        return self.items[index] if self.items else None

    def lset(self, key, index, value):
        self.items[index] = value

    def lpush(self, key, value):
        self.items.insert(0, value)

    def ltrim(self, key, start, end):
        self.items = self.items[start : end + 1]

    def lrange(self, key, start, end):
        return list(self.items)

    def delete(self, key):
        self.items = []


@pytest.fixture
def fake(settings, monkeypatch):
    settings.ERRORLOG_ENABLED = True
    redis = FakeRedis()
    monkeypatch.setattr(errorlog, "_client", lambda: redis)
    monkeypatch.setattr(errorlog.RedisHandler, "_redis", lambda self: redis)
    monkeypatch.setenv("SSS_SERVICE", "worker")
    return redis


def _log(level, message, name="apps.alerts.ingest", exc_info=None):
    handler = errorlog.RedisHandler()
    record = logging.LogRecord(name, level, __file__, 1, message, None, exc_info)
    handler.handle(record)


def test_warning_and_error_are_kept_newest_first(fake):
    _log(logging.WARNING, "slow feed")
    _log(logging.ERROR, "feed failed")
    _log(logging.INFO, "polled")
    rows = errorlog.entries()
    assert [r["message"] for r in rows] == ["feed failed", "slow feed"]
    assert rows[0]["service"] == "worker"
    assert rows[0]["logger"] == "apps.alerts.ingest"
    assert [r["message"] for r in errorlog.entries(level="error")] == ["feed failed"]


def test_repeats_are_counted_on_one_row(fake):
    for _ in range(3):
        _log(logging.ERROR, "upstream 503")
    _log(logging.ERROR, "other")
    _log(logging.ERROR, "upstream 503")
    rows = errorlog.entries()
    assert [(r["message"], r["count"]) for r in rows] == [
        ("upstream 503", 1),
        ("other", 1),
        ("upstream 503", 3),
    ]


def test_traceback_is_kept(fake):
    try:
        raise ValueError("bad value")
    except ValueError:
        import sys

        _log(logging.ERROR, "task crashed", exc_info=sys.exc_info())
    row = errorlog.entries()[0]
    assert "ValueError: bad value" in row["trace"]


def test_secrets_are_masked(fake, monkeypatch):
    monkeypatch.setenv("SLACK_SIGNING_SECRET", "abcdef0123456789")
    _log(
        logging.ERROR,
        "connect postgres://spotter:hunter2pw@db/x failed; secret abcdef0123456789; "
        "token=xyz12345 Authorization: Bearer eyJhbGciOiJIUzI1 slack xoxb-123-456-abc",
    )
    message = errorlog.entries()[0]["message"]
    for secret in ("hunter2pw", "abcdef0123456789", "xyz12345", "eyJhbGciOiJIUzI1", "xoxb-123"):
        assert secret not in message
    assert "postgres://spotter:***@db/x" in message


def test_secret_key_is_masked(fake, settings):
    settings.SECRET_KEY = "django-very-secret-key-value"
    _log(logging.WARNING, "signed with django-very-secret-key-value")
    assert "very-secret" not in errorlog.entries()[0]["message"]


def test_not_found_warnings_are_skipped(fake):
    _log(logging.WARNING, "Not Found: /wp-login.php", name="django.request")
    _log(logging.ERROR, "Internal Server Error: /map/", name="django.request")
    assert [r["message"] for r in errorlog.entries()] == ["Internal Server Error: /map/"]


def test_keep_limit(fake, settings):
    settings.ERRORLOG_KEEP = 3
    for n in range(5):
        _log(logging.WARNING, f"w{n}")
    assert [r["message"] for r in errorlog.entries()] == ["w4", "w3", "w2"]


def test_redis_down_never_raises_and_backs_off(settings, monkeypatch):
    settings.ERRORLOG_ENABLED = True
    calls = []

    def broken(self):
        calls.append(1)
        raise ConnectionError("down")

    monkeypatch.setattr(errorlog.RedisHandler, "_redis", broken)
    handler = errorlog.RedisHandler()
    for _ in range(3):
        handler.handle(logging.LogRecord("x", logging.ERROR, __file__, 1, "boom", None, None))
    assert len(calls) == 1


def test_disabled_stores_nothing(fake, settings):
    settings.ERRORLOG_ENABLED = False
    _log(logging.ERROR, "nope")
    assert errorlog.entries() == []


def test_service_filter(fake, monkeypatch):
    _log(logging.ERROR, "from worker")
    monkeypatch.setenv("SSS_SERVICE", "web")
    _log(logging.ERROR, "from web")
    assert errorlog.services() == ["web", "worker"]
    assert [r["message"] for r in errorlog.entries(service="web")] == ["from web"]


@ADMIN_URLS
def test_errors_page_under_status_menu(fake, admin_client, settings, monkeypatch):
    settings.SERVICE_ROLE = "admin"
    _log(logging.ERROR, "feed failed")
    status = admin_client.get("/config/status/").content.decode()
    assert 'href="/config/status/errors/"' in status and 'id="errorlog"' not in status
    assert "<h2>Events</h2>" not in status
    monkeypatch.setattr(
        "apps.core.status.events",
        lambda: [{"at": "2026-12-17T15:00:00+00:00", "message": "Ingest paused"}],
    )
    page = admin_client.get("/config/status/errors/").content.decode()
    assert "feed failed" in page and 'id="errorlog"' in page and "Ingest paused" in page


@ADMIN_URLS
def test_panel_refresh_and_clear(fake, admin_client):
    _log(logging.ERROR, "feed failed")
    panel = admin_client.get("/config/status/errors/panel/").content.decode()
    assert "feed failed" in panel and 'hx-trigger="every 5s' in panel
    paused = admin_client.get("/config/status/errors/panel/?live=0").content.decode()
    assert "every 5s" not in paused
    admin_client.post("/config/status/errors/clear/")
    assert errorlog.entries() == []


def test_gunicorn_log_gets_the_handler(monkeypatch):
    from spotter import gunicorn_conf

    logger = logging.getLogger("gunicorn.error")
    monkeypatch.setattr(logger, "handlers", [])
    gunicorn_conf.on_starting(None)
    gunicorn_conf.on_starting(None)
    assert sum(isinstance(h, errorlog.RedisHandler) for h in logger.handlers) == 1


@ADMIN_URLS
def test_panel_needs_staff(fake, client):
    response = client.get("/config/status/errors/panel/")
    assert response.status_code in (302, 404)


@ADMIN_URLS
def test_redis_down_panel_says_so(settings, admin_client, monkeypatch):
    def down():
        raise ConnectionError("down")

    monkeypatch.setattr(errorlog, "_client", down)
    panel = admin_client.get("/config/status/errors/panel/").content.decode()
    assert "Error log unavailable" in panel
