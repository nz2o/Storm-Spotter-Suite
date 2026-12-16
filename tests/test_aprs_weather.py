"""APRS weather and telemetry (FR-178): what the monitor keeps, its API, and the app's map
layer and settings."""

import json
from datetime import timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone

from apps.aprs import config, sync
from apps.aprsmon import listen
from apps.aprsmon.keys import hash_key
from apps.aprsmon.models import Monitor, Site, Station, Telemetry, Weather, WeatherObs
from apps.aprsmon.views import decode_telemetry

pytestmark = pytest.mark.django_db
MON = "http://aprs-api:8000"
ALABAMA = MultiPolygon(Polygon.from_bbox((-88.0, 32.0, -85.0, 34.5)), srid=4326)
KEY = "aprs_test-key-for-site-one"
WX = "KD4WX>APRS,TCPIP*,qAC,T2:@092345z3330.00N/08645.00W_220/004g005t{t}r000p001P002h50b10132"


@pytest.fixture
def site():
    return Site.objects.create(
        name="one", key_hash=hash_key(KEY), key_prefix=KEY[:12], area=ALABAMA,
        config={"history": "full", "measure_only": False, "retention_hours": 72,
                "weather": "latest", "telemetry": False},
    )  # fmt: skip


def run(lines, start=None, step=60):
    Monitor.get()
    proc, now = listen.Processor(listen.load_sites()), start or timezone.now()
    for i, line in enumerate(lines):
        proc.feed(line, now + timedelta(seconds=step * i))
    listen.write(proc.take(now), now)
    return proc


def test_weather_latest_history_and_off(site):
    run([WX.format(t="070"), WX.format(t="071")])
    w = Weather.objects.get()
    assert w.callsign == "KD4WX" and w.temp_f == 71 and w.pressure_mb == 1013.2
    assert not WeatherObs.objects.exists()
    site.config = {**site.config, "weather": "full"}
    site.save()
    Weather.objects.all().delete()
    run([WX.format(t="070"), WX.format(t="071"), WX.format(t="072")], step=360)
    assert list(WeatherObs.objects.order_by("heard_at").values_list("temp_f", flat=True)) == [
        70, 72,
    ]  # at most one row per 10 minutes  # fmt: skip
    site.config = {**site.config, "weather": "off"}
    site.save()
    Weather.objects.all().delete()
    run([WX.format(t="070")])
    assert not Weather.objects.exists()
    site.config = {**site.config, "weather": "latest", "measure_only": True}
    site.save()
    run([WX.format(t="070")])
    assert not Weather.objects.exists()


def test_positionless_weather_uses_the_last_position(site):
    run([
        "CW1234>APRS,TCPIP*,qAC,T2:!3331.00N/08646.00W_PHG",
        "CW1234>APRS,TCPIP*,qAC,T2:_10090556c180s010g015t060h40b10100",
    ])  # fmt: skip
    w = Weather.objects.get(callsign="CW1234")
    assert w.wind_mph == 10 and w.temp_f == 60 and round(w.location.y, 3) == 33.517


def test_telemetry_kept_only_when_asked(site):
    lines = [
        "K4DIG>APRS,qAR,W4X:!3330.00N/08645.00W#digi",
        "K4DIG>APRS,qAR,W4X::K4DIG    :PARM.Battery,Temp,,,,AC",
        "K4DIG>APRS,qAR,W4X::K4DIG    :UNIT.Volts,degC,,,,on",
        "K4DIG>APRS,qAR,W4X::K4DIG    :EQNS.0,0.075,0,0,0.5,-40,0,1,0,0,1,0,0,1,0",
        "K4DIG>APRS,qAR,W4X:T#005,184,130,0,0,0,10000000",
    ]
    proc = run(lines)
    assert not Telemetry.objects.exists() and proc.tvals["K4DIG"]["values"][0] == 184
    site.config = {**site.config, "telemetry": True}
    site.save()
    run(lines)
    t = Telemetry.objects.get()
    decoded = decode_telemetry(t.values, t.bits, t.defs)
    assert decoded[0] == {"name": "Battery", "value": 13.8, "unit": "Volts"}
    assert decoded[1] == {"name": "Temp", "value": 25.0, "unit": "degC"}
    assert {"name": "AC", "value": "on", "unit": "on"} in decoded


@pytest.mark.urls("spotter.urls_aprs")
def test_weather_api(client, site):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {KEY}"}
    site.config = {**site.config, "weather": "full"}
    site.save()
    run([WX.format(t="070")])
    got = client.get("/v1/weather", {"bbox": "-87,33,-86,34"}, **auth).json()["weather"]
    assert [(w["callsign"], w["temp_f"]) for w in got] == [("KD4WX", 70)]
    assert client.get("/v1/weather", {"bbox": "-80,40,-79,41"}, **auth).json()["weather"] == []
    hist = client.get("/v1/weather", {"history": "KD4WX"}, **auth).json()["history"]
    assert hist[0]["temp_f"] == 70
    body = {"version": "w", "history": "full", "weather": "nonsense", "telemetry": True,
            "area": json.loads(ALABAMA.geojson)}  # fmt: skip
    assert client.put("/v1/config", json.dumps(body), "application/json", **auth).status_code == 200
    site.refresh_from_db()
    assert site.config["weather"] == "latest" and site.config["telemetry"] is True


def test_housekeeping_deletes_old_weather(site):
    run([WX.format(t="070")], start=timezone.now() - timedelta(hours=80))
    listen.housekeeping(listen.load_sites(), timezone.now())
    assert not Weather.objects.exists()


# --- the app -------------------------------------------------------------------------------------


@pytest.fixture
def monitor(settings):
    settings.APRS_MONITOR_URL = MON
    settings.APRS_MONITOR_KEY = "aprs_site-key"
    config.save({"enabled": True, "who_shows": "all"})
    import redis

    r = redis.Redis.from_url(settings.REDIS_URL)
    for key in r.scan_iter("sss:cache:map:aprs*"):
        r.delete(key)
    return settings


def test_sync_sends_weather_settings(monitor):
    config.save({"weather": "full", "telemetry": True})
    body = sync.body()
    assert body["weather"] == "full" and body["telemetry"] is True


@respx.mock
def test_weather_map_layer(client, monitor):
    respx.get(f"{MON}/v1/weather").respond(json={"weather": [
        {"callsign": "KD4WX", "lat": 33.5, "lon": -86.75, "temp_f": 70, "wind_mph": 4,
         "wind_dir": 220, "via_rf": True, "heard_at": timezone.now().isoformat()},
    ]})  # fmt: skip
    data = client.get("/map/aprs-weather/?bbox=-87,33,-86,34").json()
    assert data["weather"][0]["temp_f"] == 70
    page = client.get("/").content.decode()
    assert "aprsWxUrl" in page and "aprsWxHistoryUrl" in page and '""' in page
    config.save({"weather": "full"})
    assert '/map/aprs-weather/"' in client.get("/").content.decode()
    config.save({"weather": "off"})
    assert client.get("/map/aprs-weather/").json() == {"off": True}
    assert "aprsWxUrl" not in client.get("/").content.decode()


@respx.mock
def test_station_trail_carries_telemetry(client, monitor):
    now = timezone.now().isoformat()
    respx.get(f"{MON}/v1/station/K4DIG").respond(json={
        "station": {"callsign": "K4DIG", "owner": "", "lat": 33.5, "lon": -86.8,
                    "kind": "digipeater", "symbol": "/#", "via_rf": True, "last_heard": now},
        "track": [], "telemetry": [{"name": "Battery", "value": 13.8, "unit": "V"}],
        "telemetry_at": now,
    })  # fmt: skip
    data = client.get("/map/aprs/K4DIG/").json()
    assert data["telemetry"][0]["value"] == 13.8 and data["telemetryAt"] == now


@pytest.mark.urls("spotter.urls_admin")
def test_config_weather_settings(admin_client, monitor):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{MON}/v1/census").respond(json={"rows": []})
        mock.put(f"{MON}/v1/config").respond(json={"applied_version": "x", "limits": {}})
        mock.get(f"{MON}/v1/status").respond(json={"connected": True})
        assert "Weather and telemetry" in admin_client.get("/config/aprs/").content.decode()
        admin_client.post("/config/aprs/save/", {"enabled": "on", "history": "full",
                                                 "weather": "full", "telemetry": "on",
                                                 "weather_layer_default_on": "on"})  # fmt: skip
    cfg = config.get()
    assert cfg["weather"] == "full" and cfg["telemetry"] and cfg["weather_layer_default_on"]
    assert Station.objects.count() == 0
