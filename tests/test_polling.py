"""Admin-editable poll intervals and the dispatcher."""

from datetime import UTC, timedelta

import pytest
from django.utils import timezone

from apps.core import polling

pytestmark = pytest.mark.django_db


def test_defaults_and_spc_outlooks_every_two_minutes():
    intervals = polling.intervals()
    assert intervals["alerts"] == 30 and intervals["spc_outlooks"] == 120
    assert intervals["text_products"] == 900 and intervals["expire"] == 60


def test_override_clamps_and_reset():
    assert polling.set_interval("alerts", 5) == 15  # minimum
    assert polling.set_interval("lsr", 99999) == polling.MAX_SECONDS
    assert polling.set_interval("spc_outlooks", 90) == 90
    assert polling.intervals()["spc_outlooks"] == 90
    polling.reset_interval("spc_outlooks")
    assert polling.intervals()["spc_outlooks"] == 120


def test_dispatch_starts_due_feeds_only():
    sent = []
    t0 = timezone.now()
    first = polling.dispatch(now=t0, send=sent.append)
    assert set(first) == {f.key for f in polling.FEEDS}  # everything due on first run
    assert polling.dispatch(now=t0 + timedelta(seconds=10), send=sent.append) == []
    # Every 20 s: APRS live locations; every 30 s: alerts, APRS messages and placefiles.
    assert polling.dispatch(now=t0 + timedelta(seconds=20), send=sent.append) == ["aprs_live"]
    assert polling.dispatch(now=t0 + timedelta(seconds=31), send=sent.append) == [
        "alerts",
        "aprs_messages",
        "placefiles",
    ]
    polling.set_interval("expire", 30)
    later = polling.dispatch(now=t0 + timedelta(seconds=61), send=sent.append)
    assert "expire" in later and "lsr" not in later
    assert "apps.alerts.tasks.ingest_alerts" in sent


@pytest.mark.urls("spotter.urls_admin")
def test_polling_page(admin_client):
    page = admin_client.get("/config/polling/").content.decode()
    assert "SPC outlooks" in page and "Last started" in page
    response = admin_client.post("/config/polling/spc_outlooks/", {"seconds": "60"})
    assert b"Saved: every 60 s." in response.content
    assert polling.intervals()["spc_outlooks"] == 60
    response = admin_client.post("/config/polling/alerts/", {"seconds": "1"})
    assert b"adjusted to the allowed range" in response.content
    admin_client.post("/config/polling/spc_outlooks/", {"reset": "1"})
    assert polling.intervals()["spc_outlooks"] == 120


def test_run_now_starts_a_feed_at_once_and_counts_as_its_last_start():
    from apps.alerts import conditions

    sent = []
    t0 = timezone.now()
    polling.dispatch(now=t0, send=sent.append)
    sent.clear()
    assert not conditions.is_wanted("river_gauges")
    feed = polling.run_now("river_gauges", now=t0 + timedelta(seconds=10), send=sent.append)
    assert feed.key == "river_gauges" and sent == ["apps.alerts.tasks.ingest_river_gauges"]
    assert conditions.is_wanted("river_gauges")  # a forced run isn't skipped as idle
    # Not started again by the regular poll until its interval has passed since then.
    later = polling.dispatch(now=t0 + timedelta(seconds=905), send=sent.append)
    assert "river_gauges" not in later
    polling.run_now("lsr", send=sent.append)
    assert not conditions.is_wanted("lsr") and sent[-1] == "apps.alerts.tasks.ingest_lsr"


@pytest.mark.urls("spotter.urls_admin")
def test_fetch_now_button(admin_client, monkeypatch):
    sent = []
    monkeypatch.setattr(
        polling, "run_now", lambda key: sent.append(key) or polling.FEEDS_BY_KEY[key]
    )
    page = admin_client.get("/config/polling/").content.decode()
    assert "Fetch now" in page and "/config/polling/river_gauges/run/" in page
    response = admin_client.post("/config/polling/river_gauges/run/")
    assert b"Started: River gauges" in response.content and sent == ["river_gauges"]
    assert admin_client.post("/config/polling/nope/run/").status_code == 404


@pytest.mark.urls("spotter.urls_admin")
def test_status_shows_feed_and_event_times_in_the_viewers_zone(admin_client, settings):
    from datetime import datetime

    from apps.core import status
    from apps.reports import config as report_config

    settings.SERVICE_ROLE = "admin"
    report_config.save(default_tz="America/Chicago")
    when = datetime(2026, 12, 13, 3, 39, 53, tzinfo=UTC)
    status.set_feed("river_gauges", True, "315 gauges", now=when)
    status.add_event("Something happened", now=when)
    page = admin_client.get("/config/status/").content.decode()
    assert "2026-12-12 21:39:53 CST" in page  # not 2026-12-13T03:39:53 (UTC)
    assert "2026-12-13T03:39:53" not in page and "Last poll (UTC)" not in page


def test_noaa_weather_radio_is_daily_and_can_go_to_a_week():
    from apps.core import polling

    feed = polling.FEEDS_BY_KEY["nwr"]
    assert polling.intervals()["nwr"] == 86400
    assert polling.set_interval("nwr", 30 * 86400) == 7 * 86400
    assert polling.set_interval("lsr", 86400) == 3600  # the others still stop at an hour
    assert feed.minimum == 3600
