"""Test warnings (owner request 2026-12-19): an administrator draws a pretend warning around
any spot; it's seen only by them or by everyone signed in, marked TEST, and kept out of the
relay, history and the default Alert manager."""

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.alerts import ingest, testwarn
from apps.alerts.models import Alert, EventType
from apps.aprs import messages as aprs_messages
from apps.core import mapdata
from apps.slack import testing as slack_testing
from apps.whereabouts import mine

from .test_alert_inside import IN, OUT, FakeBot, tracked

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fresh():
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def members(django_user_model):
    def make(username, **fields):
        return django_user_model.objects.create_user(username, password="x", **fields)

    return make


def tornado():
    return EventType.objects.get(name="Tornado Warning")


def test_polygon_holds_the_spot_and_the_default_manager_leaves_tests_out(members):
    admin = members("admin", is_staff=True)
    alert = testwarn.create(tornado(), IN.y, IN.x, "here", admin, radius_km=10)
    assert alert.geom.contains(IN) and not alert.geom.contains(OUT)
    assert not Alert.objects.filter(pk=alert.pk).exists()
    assert Alert.with_tests.filter(pk=alert.pk, is_test=True).exists()
    assert alert.headline.startswith("TEST")
    assert list(mapdata.active_alerts()) == []  # relay, history: real alerts only


def test_who_sees_it(members, client):
    admin = members("admin", is_staff=True)
    other = members("other")
    private = testwarn.create(tornado(), IN.y, IN.x, "here", admin)
    assert [a.pk for a in mapdata.active_alerts(viewer=admin)] == [private.pk]
    assert list(mapdata.active_alerts(viewer=other)) == []
    url = reverse("alert-detail", args=[private.pk])
    client.force_login(other)
    assert client.get(url).status_code == 404
    client.force_login(admin)
    page = client.get(url).content.decode()
    assert "TEST Tornado Warning" in page and "not from the NWS" in page
    feature = client.get(reverse("map-data")).json()["alerts"]["features"][0]
    assert feature["properties"]["test"] and "?test=" in feature["properties"]["reportUrl"]
    Alert.with_tests.filter(pk=private.pk).update(test_public=True)
    assert len(mapdata.active_alerts(viewer=other)) == 1
    client.logout()
    assert client.get(url).status_code == 404  # never shown to people not signed in
    assert client.get(reverse("map-data")).json()["alerts"]["features"] == []


def test_my_alerts_and_direct_messages(members, monkeypatch, client):
    bot = FakeBot()
    monkeypatch.setattr(aprs_messages, "_bot", lambda: bot)
    admin = members("admin", is_staff=True, slack_user_id="UADM")
    tracked(admin, IN)
    other = members("other", slack_user_id="UOTH")
    tracked(other, IN)
    alert = testwarn.create(tornado(), IN.y, IN.x, "here", admin)
    assert mine.alert_dms() == 1  # only the admin may see a private test
    channel, text = bot.sent[0]
    assert channel == "UADM" and "TEST MESSAGE ONLY" in text and "take shelter" not in text
    client.force_login(admin)
    assert "TEST Tornado Warning" in client.get(reverse("alerts-mine")).content.decode()
    testwarn.end(alert)
    assert list(mapdata.active_alerts(viewer=admin)) == []


def test_expires_without_reaching_the_relay(members):
    admin = members("admin", is_staff=True)
    alert = testwarn.create(tornado(), IN.y, IN.x, "here", admin, minutes=15)
    later = timezone.now() + timezone.timedelta(minutes=20)
    assert ingest.expire_alerts(later) == []
    alert.refresh_from_db()
    assert alert.status == Alert.Status.EXPIRED


@pytest.mark.urls("spotter.urls_admin")
def test_console(members, client, monkeypatch):
    admin = members("admin", is_staff=True, is_superuser=True)
    client.force_login(admin)
    assert "Make a test warning" in client.get(reverse("console:streams")).content.decode()
    sent = []
    monkeypatch.setattr(slack_testing, "send_test_warning",
                        lambda alert, who: sent.append(alert) or (True, "posted"))  # fmt: skip
    url = reverse("console:test-warning-create")
    page = client.post(
        url,
        {
            "where": "33.5, -86.5",
            "event_type": tornado().pk,
            "radius": "10",
            "minutes": "30",
            "channel": "on",
        },
    ).content.decode()
    assert "Test Tornado Warning made around 33.5000, -86.5000" in page and "posted" in page
    alert = Alert.with_tests.get(is_test=True)
    assert sent == [alert] and alert.test_by == admin and not alert.test_public
    from apps.reports import geocode

    monkeypatch.setattr(geocode, "lookup", lambda queries, remember=True: None)
    assert "find &#x27;Nowhere Town&#x27;" in client.post(url, {
        "where": "Nowhere Town", "event_type": tornado().pk, "radius": "10", "minutes": "30",
    }).content.decode()  # fmt: skip
    members("k4me", callsign="K4ME")
    page = client.post(
        url, {"where": "K4ME", "event_type": tornado().pk, "radius": "10", "minutes": "30"}
    ).content.decode()
    assert "don&#x27;t know where K4ME is" in page
    client.post(reverse("console:test-warning-end", args=[alert.pk]))
    alert.refresh_from_db()
    assert alert.status == Alert.Status.CANCELLED


def test_drawn_shapes():
    square = [[33.4, -86.6], [33.4, -86.4], [33.6, -86.4], [33.6, -86.6]]
    geom = testwarn.drawn(square)
    assert geom.geom_type == "MultiPolygon" and geom.contains(IN) and not geom.contains(OUT)
    bowtie = testwarn.drawn([[33.4, -86.6], [33.6, -86.4], [33.4, -86.4], [33.6, -86.6]])
    assert not bowtie.empty  # crossing edges: what it encloses
    for bad in ([[33.4, -86.6], [33.4, -86.4]], [["x", 1], [2, 3], [4, 5]],
                [[30, -100], [30, -80], [45, -80], [45, -100]]):  # fmt: skip
        with pytest.raises(testwarn.TestWarningError):
            testwarn.drawn(bad)


@pytest.mark.urls("spotter.urls_admin")
def test_console_drawn_shape_and_lookup(members, client):
    import json

    admin = members("admin", is_staff=True, is_superuser=True)
    client.force_login(admin)
    got = client.get(reverse("console:test-warning-lookup"), {"q": "33.5, -86.5"}).json()
    assert got == {"ok": True, "lat": 33.5, "lon": -86.5, "label": "33.5000, -86.5000"}
    assert not client.get(reverse("console:test-warning-lookup"), {"q": ""}).json()["ok"]
    square = [[33.4, -86.6], [33.4, -86.4], [33.6, -86.4], [33.6, -86.6]]
    page = client.post(reverse("console:test-warning-create"), {
        "shape": json.dumps(square), "where": "", "event_type": tornado().pk,
        "radius": "10", "minutes": "30",
    }).content.decode()  # fmt: skip
    assert "over a drawn area (a drawn area)" in page and 'data-tw-result="ok"' in page
    alert = Alert.with_tests.get(is_test=True)
    assert alert.geom.contains(IN) and alert.area_desc == "around a drawn area"
    assert f'"id": {alert.pk}' in page  # shown on the console map
