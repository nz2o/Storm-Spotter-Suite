"""The app side of APRS (FR-169, FR-173): settings, the sync to the monitor, the map layer's
Who shows filter, and Config → APRS. The monitor is mocked with respx."""

import json

import httpx
import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon

from apps.accounts.models import User
from apps.alerts.models import Office
from apps.aprs import config, sync
from apps.core import status

pytestmark = pytest.mark.django_db
MON = "http://aprs-api:8000"


@pytest.fixture(autouse=True)
def no_cached_layer(settings):
    """The layer's answers are cached in redis for a few seconds; start each test without."""
    import redis

    r = redis.Redis.from_url(settings.REDIS_URL)
    for key in r.scan_iter("sss:cache:map:aprs:*"):
        r.delete(key)


@pytest.fixture
def monitor(settings):
    settings.APRS_MONITOR_URL = MON
    settings.APRS_MONITOR_KEY = "aprs_site-key"
    return settings


@pytest.fixture
def bmx():
    return Office.objects.create(
        code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True, is_primary=True,
        boundary=MultiPolygon(Polygon.from_bbox((-88.0, 32.0, -85.0, 34.5)), srid=4326),
    )  # fmt: skip


def station(call, kind="moving", owner="", **extra):
    return {
        "callsign": call, "owner": owner, "lat": 33.5, "lon": -86.8, "kind": kind,
        "symbol": "/>", "course": 90, "speed_kt": 30.0, "altitude_ft": None, "ambiguity": 0,
        "comment": "hi", "status": "", "freq": "146.940", "tone": "T100", "offset_khz": -600,
        "mice_status": "", "device": "APRSdroid", "via_rf": True, "igate": "W4GATE-10",
        "last_heard": "2026-12-14T20:00:00+00:00", **extra,
    }  # fmt: skip


def test_settings_defaults_and_limits():
    cfg = config.get()
    assert not cfg["enabled"] and cfg["measure_only"] and cfg["layer_default_on"] is False
    assert cfg["store"]["moving"] == "full" and cfg["store"]["fixed"] == "latest"
    cfg = config.save({"margin_km": 9999, "retention_hours": 500, "history": "bogus",
                       "store": {"moving": "nope", "fixed": "off"}})  # fmt: skip
    assert cfg["margin_km"] == 500 and cfg["retention_hours"] == 72 and cfg["history"] == "full"
    assert cfg["store"]["moving"] == "full" and cfg["store"]["fixed"] == "off"


def test_area_adds_the_margin(bmx):
    plain = sync.area(0)
    wider = sync.area(150)
    lons = [p[0] for p in wider["coordinates"][0][0]]
    assert plain["type"] == wider["type"] == "MultiPolygon"
    assert min(lons) < -89.4 and max(lons) > -83.6  # about 1.6° of longitude at 33°N


def test_sync_when_not_configured(settings):
    settings.APRS_MONITOR_URL = ""
    assert sync.sync()["configured"] is False
    assert status.feeds()["aprs"]["detail"].startswith("Off")
    config.save({"enabled": True})
    sync.sync()
    assert "Not configured" in status.feeds()["aprs"]["detail"]


def test_sync_pushes_settings_and_reads_status(monitor, bmx):
    config.save({"enabled": True, "measure_only": False})
    with respx.mock() as mock:
        put = mock.put(f"{MON}/v1/config").mock(
            side_effect=lambda request: httpx.Response(
                200, json={"applied_version": json.loads(request.content)["version"], "limits": {}}
            )
        )
        mock.get(f"{MON}/v1/status").respond(json={
            "connected": True, "stations": 12, "site_packets_per_second": 1.5})  # fmt: skip
        value = sync.sync()
    sent = json.loads(put.calls[0].request.content)
    assert put.calls[0].request.headers["Authorization"] == "Bearer aprs_site-key"
    assert sent["area"]["type"] == "MultiPolygon" and not sent["measure_only"]
    assert value["applied_version"] == sent["version"] == sync.body()["version"]
    assert "12 stations" in status.feeds()["aprs"]["detail"]

    config.save({"enabled": False})
    assert sync.body()["area"] is None  # off: the monitor stops listening for this site

    with respx.mock() as mock:
        mock.put(f"{MON}/v1/config").respond(401)
        assert "key" in sync.sync()["error"]


def test_a_dropped_connection_is_only_a_problem_if_it_lasts(monitor, bmx):
    from datetime import timedelta

    from django.utils import timezone

    config.save({"enabled": True})

    def run(last_packet):
        with respx.mock() as mock:
            mock.put(f"{MON}/v1/config").respond(json={"applied_version": "x", "limits": {}})
            mock.get(f"{MON}/v1/status").respond(json={
                "connected": False, "detail": "Reconnecting: server closed the connection",
                "last_packet_at": (timezone.now() - last_packet).isoformat(),
            })  # fmt: skip
            sync.sync()
        return status.feeds()["aprs"]

    feed = run(timedelta(seconds=30))
    assert feed["ok"] and feed["detail"].startswith("Reconnecting to APRS-IS")
    feed = run(timedelta(minutes=10))
    assert not feed["ok"] and feed["detail"].startswith("Monitor not connected")


def test_map_layer_off_until_enabled_and_configured(client, monitor):
    assert client.get("/map/aprs/").json() == {"off": True}
    assert "aprsUrl" not in client.get("/").content.decode()
    config.save({"enabled": True, "layer_default_on": True})
    page = client.get("/").content.decode()
    assert '"aprsUrl": "/map/aprs/"' in page and '"aprsDefaultOn": true' in page


@pytest.mark.parametrize(
    ("who", "expected"),
    [("all", {"KD4SAM-9", "CW1234", "NET-1", "K4FAR"}),
     ("no_infra", {"KD4SAM-9", "NET-1", "K4FAR"}),
     ("registered", {"KD4SAM-9", "NET-1"})],
)  # fmt: skip
def test_who_shows(client, monitor, who, expected):
    sam = User.objects.create_user("sam", "sam@example.org", "x", callsign="KD4SAM",
                                   approval_status=User.Approval.APPROVED)  # fmt: skip
    config.save({"enabled": True, "who_shows": who})
    if who == "registered":
        # Would tell an anonymous visitor who belongs to the site: signed-in viewers only.
        assert client.get("/map/aprs/").json() == {"off": True}
        assert "aprsUrl" not in client.get("/").content.decode()
        client.force_login(sam)
    rows = [station("KD4SAM-9"), station("CW1234", kind="weather"),
            station("NET-1", kind="object", owner="KD4SAM"), station("K4FAR")]  # fmt: skip
    with respx.mock() as mock:
        mock.get(f"{MON}/v1/stations").respond(json={"stations": rows, "truncated": False})
        data = client.get("/map/aprs/?bbox=-87.3,33.1,-86.2,34.0").json()
    assert {s["call"] for s in data["stations"]} == expected
    sam = next(s for s in data["stations"] if s["call"] == "KD4SAM-9")
    assert sam["icon"] == "🚗" and sam["symbol"] == "Car" and sam["rf"] and sam["freq"] == "146.940"


def test_emergency_and_station_trail(client, monitor):
    config.save({"enabled": True, "who_shows": "all"})
    with respx.mock() as mock:
        mock.get(f"{MON}/v1/stations").respond(json={"stations": [
            station("K4HELP", mice_status="Emergency")]})  # fmt: skip
        mock.get(f"{MON}/v1/station/K4HELP").respond(
            json={
                "station": station("K4HELP"),
                "track": [[33.5, -86.8, "2026-12-14T20:00:00+00:00"]],
            }
        )
        mock.get(f"{MON}/v1/station/NOPE").respond(404)
        data = client.get("/map/aprs/").json()
        assert data["stations"][0]["emergency"] == "emergency"
        assert len(client.get("/map/aprs/K4HELP/").json()["track"]) == 1
        assert client.get("/map/aprs/NOPE/").status_code == 404
    config.save({"who_shows": "net"})  # K4HELP isn't checked in to a net
    assert client.get("/map/aprs/K4HELP/").status_code == 404  # anonymous: no layer at all
    client.force_login(User.objects.create_user("viewer", "v@example.org", "x"))
    with respx.mock() as mock:
        mock.get(f"{MON}/v1/station/K4HELP").respond(json={"station": station("K4HELP"),
                                                             "track": []})  # fmt: skip
        assert client.get("/map/aprs/K4HELP/").status_code == 404


@pytest.mark.urls("spotter.urls_admin")
def test_config_page(admin_client, monitor, bmx):
    census = {"since": "2026-12-14T18:00:00+00:00", "seconds": 7200, "rows": [
        {"packet_kind": "position", "station_kind": "moving", "via_rf": True, "positioned": True,
         "packets": 720, "history_rows": 240},
        {"packet_kind": "message", "station_kind": "other", "via_rf": False,
         "positioned": False, "packets": 20, "history_rows": 0},
    ]}  # fmt: skip
    with respx.mock() as mock:
        mock.get(f"{MON}/v1/census").respond(json=census)
        mock.put(f"{MON}/v1/config").respond(json={"applied_version": "x", "limits": {}})
        mock.get(f"{MON}/v1/status").respond(json={"connected": True, "stations": 3})
        mock.get(f"{MON}/v1/recent").respond(json={"lines": ["K4A>APRS:>hello <b>"]})
        page = admin_client.get("/config/aprs/").content.decode()
        assert "What&#x27;s in the feed" in page or "What's in the feed" in page
        assert "360" in page  # moving: 720 packets over 2 hours
        assert "Counted only for now" not in page  # messages are kept now (FR-175)
        assert "Connected to" in page  # read live, though no sync has stored a status yet
        response = admin_client.post("/config/aprs/save/", {
            "enabled": "on", "margin_km": "100", "history": "latest", "retention_hours": "24",
            "store_moving": "full", "who_shows": "registered", "emergency": "highlight",
            "idle_seconds": "1000",
        })  # fmt: skip
        assert response.status_code == 302
        recent = admin_client.get("/config/aprs/recent/").content.decode()
    cfg = config.get()
    assert cfg["enabled"] and not cfg["measure_only"] and cfg["history"] == "latest"
    assert cfg["margin_km"] == 100 and cfg["who_shows"] == "registered"
    assert cfg["idle_seconds"] == 300 and sync.body()["idle_seconds"] == 300
    assert "&lt;b&gt;" in recent  # raw packets are escaped
