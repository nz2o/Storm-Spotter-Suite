"""Upstream API monitoring: counters, 429 detection, Retry-After and cooldowns."""

from datetime import timedelta

import httpx
import pytest
import respx
from django.utils import timezone

from apps.alerts.nws import NWSClient, NWSError, NWSRateLimited
from apps.core import polling, status, upstream
from apps.slack.delivery import DeliveryError, Webhook

pytestmark = pytest.mark.django_db
API = "https://api.weather.gov"


def counts(host):
    return next(r for r in upstream.snapshot() if r["host"] == host)


def test_outcomes_are_counted_per_host():
    with respx.mock(base_url=API) as mock:
        mock.get("/a").respond(200, json={})
        mock.get("/b").respond(304)
        mock.get("/c").respond(404, json={})
        client = NWSClient(sleep=lambda s: None)
        client.get_json("/a")
        client.get_json("/b", use_etag=True)
        with pytest.raises(NWSError):
            client.get_json("/c")
    row = counts("api.weather.gov")
    assert row["counts"]["ok"] == 1 and row["counts"]["not_modified"] == 1
    assert row["counts"]["client_error"] == 1 and row["total"] == 3


def test_long_retry_after_stops_and_cools_down_the_host():
    with respx.mock(base_url=API) as mock:
        route = mock.get("/alerts/active").respond(429, headers={"Retry-After": "120"})
        client = NWSClient(sleep=lambda s: None)
        with pytest.raises(NWSRateLimited):
            client.get_json("/alerts/active")
        assert route.call_count == 1  # no hammering
        with pytest.raises(NWSRateLimited, match="cooling down"):
            client.get_json("/alerts/active")
        assert route.call_count == 1  # no request at all during the cooldown
    assert 100 < upstream.cooldown_remaining("api.weather.gov") <= 120
    row = counts("api.weather.gov")
    assert row["counts"]["rate_limited"] == 1 and row["last_rate_limited"]
    assert "rate-limited us (HTTP 429, Retry-After 120s)" in status.events()[0]["message"]


def test_short_retry_after_is_waited_out_inline():
    waits = []
    with respx.mock(base_url=API) as mock:
        mock.get("/x").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "2"}),
                httpx.Response(200, json={"ok": 1}),
            ]
        )
        assert NWSClient(sleep=waits.append).get_json("/x") == {"ok": 1}
    assert waits == [2]


def test_dispatcher_skips_feeds_of_a_cooling_host_only():
    from apps.alerts import spc_source

    spc_source.save_config("spc", "")  # no fallback: SPC's pause stops its feeds
    upstream.record("www.spc.noaa.gov", "rate_limited", retry_after=300)
    started = polling.dispatch(now=timezone.now(), send=lambda task: None)
    assert "spc_outlooks" not in started and "spc_mds" not in started
    assert {"alerts", "lsr", "expire"} <= set(started)


def test_spc_feeds_still_run_on_their_fallback_while_spc_is_paused():
    upstream.record("www.spc.noaa.gov", "blocked")  # default: SPC, then IEM
    started = polling.dispatch(now=timezone.now(), send=lambda task: None)
    assert {"spc_outlooks", "spc_mds"} <= set(started)


def test_slack_webhook_429_is_recorded():
    class Response:
        status_code, headers, body = 429, {"Retry-After": "30"}, ""

    class Client:
        def send(self, **kwargs):
            return Response()

    with pytest.raises(DeliveryError) as excinfo:
        Webhook("https://hooks.slack.com/x", client=Client()).post("t", [])
    assert excinfo.value.retry_after == 30
    assert counts("slack.com")["counts"]["rate_limited"] == 1


def test_counters_cover_the_last_hour_only():
    upstream.record("slack.com", "ok", now=timezone.now() - timedelta(minutes=90))
    upstream.record("slack.com", "ok", now=timezone.now() - timedelta(minutes=5))
    assert counts("slack.com")["counts"]["ok"] == 1


@pytest.mark.urls("spotter.urls_admin")
def test_status_and_polling_pages_show_upstream_health(admin_client):
    upstream.record("api.weather.gov", "rate_limited", retry_after=60)
    page = admin_client.get("/config/status/").content.decode()
    assert "Upstream APIs" in page and "api.weather.gov" in page and "paused" in page
    polling_page = admin_client.get("/config/polling/").content.decode()
    assert "rate-limited, paused" in polling_page


def test_429s_are_counted_lastingly_and_shown_on_status(client, admin_user, settings):
    from apps.core import limits
    from apps.core.models import RateLimitHit

    upstream.record("api.weather.gov", "rate_limited", retry_after=30, detail="GET /x")
    upstream.record("api.weather.gov", "rate_limited", detail="GET /y")
    upstream.record("nominatim.openstreetmap.org", "rate_limited", detail="geocode")
    upstream.record("api.weather.gov", "ok")
    hit = RateLimitHit.objects.get(name="api.weather.gov")
    assert hit.side == "upstream" and hit.hits == 2 and hit.last_detail == "GET /y"
    rows = {r["name"]: r for r in limits.summary()}
    assert rows["nominatim.openstreetmap.org"]["label"] == "OpenStreetMap Nominatim"
    assert rows["report_locate"]["counts"] == [0, 0, 0]  # site limits listed even if never hit
    old = timezone.now() - timedelta(days=10)
    limits.hit("upstream", "slack.com", now=old)
    assert {r["name"]: r for r in limits.summary()}["slack.com"]["counts"] == [0, 0, 1]
    assert any(r["host"] == "nominatim.openstreetmap.org" for r in upstream.snapshot())


@pytest.mark.urls("spotter.urls_admin")
def test_status_page_lists_rate_limit_hits(client, admin_user, settings):
    settings.SERVICE_ROLE = "admin"
    upstream.record("api.weather.gov", "rate_limited", detail="GET /x")
    client.force_login(admin_user)
    page = client.get("/config/status/").content.decode()
    assert "Rate limits hit" in page and "Outside API (429)" in page
    assert "Report form: location look-ups" in page
