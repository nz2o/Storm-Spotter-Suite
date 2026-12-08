"""Admin-editable poll intervals and the dispatcher."""

from datetime import timedelta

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
    assert polling.dispatch(now=t0 + timedelta(seconds=20), send=sent.append) == []
    # Every 30 s: alert polling and the placefile refresh check.
    assert polling.dispatch(now=t0 + timedelta(seconds=31), send=sent.append) == [
        "alerts",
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
