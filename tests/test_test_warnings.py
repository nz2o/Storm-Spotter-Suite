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
    assert "For you:" in page and "no position" in page
    assert "Inside now:" in page and "People positions is off" in page
    assert "For you:" in client.get(reverse("console:test-warning-list")).content.decode()


def test_check_says_why_not(members, monkeypatch):
    from apps.slack.delivery import DeliveryError

    admin = members("admin", is_staff=True)
    alert = testwarn.create(tornado(), IN.y, IN.x, "here", admin)
    got = mine.check(admin, alert)
    assert not got["inside"] and "don't know where you are" in got["dm"][1]
    tracked(admin, OUT)
    assert "outside it" in mine.check(admin, alert)["dm"][1]
    tracked(admin, IN)
    got = mine.check(admin, alert)
    assert got["inside"] and "isn't linked to Slack" in got["dm"][1]
    assert "pop-up notices for My Alerts are off" in got["popup"][1]
    admin.slack_user_id = "UADM"
    admin.toast_my_alerts = True
    admin.save()
    monkeypatch.setattr(mine, "_bot", lambda: None)
    assert "isn't the bot" in mine.check(admin, alert)["dm"][1]

    class Refusing(FakeBot):
        def post(self, channel, text, blocks):
            raise DeliveryError("not_in_channel")

    monkeypatch.setattr(aprs_messages, "_bot", lambda: Refusing())
    monkeypatch.setattr(mine, "_bot", lambda: Refusing())
    assert mine.alert_dms() == 0
    assert "Slack refused it: not_in_channel" in mine.check(admin, alert)["dm"][1]
    bot = FakeBot()
    monkeypatch.setattr(mine, "_bot", lambda: bot)
    assert mine.alert_dms() == 1  # tried again
    got = mine.check(admin, alert)
    assert got["dm"] == (True, "sent") and got["popup"][0]


def test_small_warnings_fill_the_slack_map():
    from apps.slack import maps

    for km in (1, 2, 5, 80):  # padded in proportion, however small
        shape = testwarn.polygon(33.5, -86.5, km)
        fx0, _, fx1, _ = maps._frame(shape).extent
        gx0, _, gx1, _ = shape.extent
        assert abs((fx1 - fx0) - (gx1 - gx0) * 1.4) < 0.001
    dot = testwarn.polygon(33.5, -86.5, 0.05)  # a pinpoint: about 2 km shown
    fx0, fy0, fx1, fy1 = maps._frame(dot).extent
    assert abs((fx1 - fx0) - 0.02) < 0.001 and abs((fy1 - fy0) - 0.02) < 0.001


@pytest.mark.urls("spotter.urls_admin")
def test_console_lists_who_is_inside_and_shows_people(members, client, monkeypatch):
    import json

    from apps.whereabouts import config as people_config

    from .test_alert_inside import people_on

    people_on()
    admin = members("admin", is_staff=True, is_superuser=True)
    alice = members("alice", first_name="Alice", callsign="K4AAA")
    tracked(alice, IN)
    assert people_config.get()["enabled"]
    testwarn.create(tornado(), IN.y, IN.x, "here", admin)
    client.force_login(admin)
    page = client.get(reverse("console:test-warning-list")).content.decode()
    assert "Inside now:</b> 1 listed" in page and "K4AAA" in page
    data = json.loads(
        page.split('id="tw-active" type="application/json">')[1].split("</script>")[0]
    )
    assert [p["calls"] for p in data["people"]] == ["K4AAA"] and len(data["shapes"]) == 1
    from apps.whereabouts import mine as mine_mod

    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(mine_mod, "my_position", boom)
    page = client.get(reverse("console:test-warning-list")).content.decode()
    assert "the check failed — RuntimeError: kaboom" in page


def test_slack_test_post_lists_and_dots_who_is_inside(members, monkeypatch):
    from apps.slack import maps, relay

    from .test_alert_inside import people_on

    people_on()  # the Slack list itself stays off (alert_slack default)
    admin = members("admin", is_staff=True)
    alice = members("alice", first_name="Alice", callsign="K4AAA")
    tracked(alice, IN)
    alert = testwarn.create(tornado(), IN.y, IN.x, "here", admin)
    assert relay._inside_text(alert) == "" and relay._inside_points(alert) == []
    assert "K4AAA" in relay._inside_text(alert, force=True)
    assert relay._inside_points(alert, force=True) == [{"lat": IN.y, "lon": IN.x, "kind": "person"}]
    drawn = {}

    def fake_render(*args, **kwargs):
        drawn.update(kwargs)
        return None

    monkeypatch.setattr(maps, "render_alert_png", fake_render)
    monkeypatch.setattr(relay, "_radar_layer", lambda *a: None)
    monkeypatch.setattr(relay, "_city_temperatures", lambda *a: [])
    sent = {}
    monkeypatch.setattr(
        slack_testing,
        "_send",
        lambda message, *a: sent.update(text=str(message.blocks)) or (True, "ok"),
    )
    monkeypatch.setattr(slack_testing, "_primary_office",
                        lambda: type("O", (), {"code": "BMX"})())  # fmt: skip
    assert slack_testing.send_test_warning(alert, "admin") == (True, "ok")
    assert drawn["points"][0]["kind"] == "person" and "K4AAA" in sent["text"]


def test_points_are_drawn_on_the_map():
    from PIL import Image

    from apps.slack import maps

    class Fake:
        pass

    image = Image.new("RGBA", (100, 100), (0, 0, 0, 255))
    original = maps._px
    try:
        maps._px = lambda m, lon, lat: (50, 50)
        maps._draw_points(Fake(), image, [{"lat": 1, "lon": 2, "kind": "person"}])
    finally:
        maps._px = original
    assert image.getpixel((50, 50))[:3] == (0x22, 0xC5, 0x5E)


def test_alert_map_styles(members, settings, monkeypatch):
    from PIL import Image

    from apps.core import basemaps
    from apps.slack import maps

    settings.MAP_TILE_URL = "https://roads.example/{z}/{x}/{y}.png"
    settings.MAP_TILE_URL_DARK = ""
    assert basemaps.alert_style() == "roads"
    sources, _ = basemaps.alert_map_sources("roads_dark")
    assert sources[0]["darken"] and sources[0]["url"] == settings.MAP_TILE_URL
    sources, label = basemaps.alert_map_sources("satellite_roads")
    assert label == "Satellite with roads"
    assert [s["url"].split("/")[2] for s in sources] == [
        "basemap.nationalmap.gov",
        "server.arcgisonline.com",
        "roads.example",
    ]
    assert sources[0]["overlays"] == basemaps.ROAD_OVERLAYS and sources[-1]["overlays"] == []
    with pytest.raises(ValueError):
        basemaps.save_alert_style("nope")
    basemaps.save_alert_style("topo_roads")
    assert basemaps.alert_style() == "topo_roads"

    # Rendering: the first source fails, the fallback draws; roads overlaid with credit.
    tried, overlays = [], []

    class FakeMap:
        def __init__(self, url):
            self.url = url

        def add_polygon(self, p):
            pass

        def _calculate_zoom(self):
            return 18

        def render(self, zoom, center):
            tried.append((self.url, zoom))
            if "nationalmap" in self.url:
                raise RuntimeError("could not download tiles")
            return Image.new("RGB", (maps.WIDTH, maps.HEIGHT), (10, 120, 10))

    monkeypatch.setattr(maps, "_map", lambda url=None: FakeMap(url))
    monkeypatch.setattr(
        maps,
        "_overlay_tiles",
        lambda m, url, what="", keep=False: (
            overlays.append(url) or Image.new("RGBA", (maps.WIDTH, maps.HEIGHT), (0, 0, 0, 0))
        ),
    )
    monkeypatch.setattr(maps, "_fill_polygons", lambda m, image, geom, fill: image)
    monkeypatch.setattr(maps, "_draw_rings", lambda *a, **k: None)
    captions = []
    monkeypatch.setattr(maps, "_draw_caption", lambda image, text: captions.append(text))
    png = maps.render_alert_png(testwarn.polygon(33.5, -86.5, 5), "Tornado Warning", True)
    assert png and "opentopomap" in tried[-1][0] and tried[-1][1] == 17  # capped at native
    assert overlays == basemaps.ROAD_OVERLAYS and "Esri" in captions[-1]


@pytest.mark.urls("spotter.urls_admin")
def test_alert_map_style_console(admin_client):
    from apps.core import basemaps

    page = admin_client.get(reverse("console:map")).content.decode()
    assert "Slack alert maps" in page and "Satellite with roads" in page
    admin_client.post(reverse("console:alert-map-settings"), {"style": "roads_dark"})
    assert basemaps.alert_style() == "roads_dark"


def test_darken_makes_light_tiles_dark():
    from PIL import Image

    from apps.slack import maps

    out = maps._darken(Image.new("RGBA", (4, 4), (245, 245, 240, 255)))
    assert sum(out.getpixel((0, 0))[:3]) < 120
