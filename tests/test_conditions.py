"""Surface observations (FR-58) and river gauges (FR-59) on the map."""

from datetime import timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.alerts import conditions
from apps.alerts.models import Office, RiverGauge, SurfaceObservation
from apps.core import status
from tests.conftest import load_fixture

pytestmark = pytest.mark.django_db
IEM = load_fixture("conditions/iem_al.json")
STATIONS = load_fixture("conditions/nws_stations_al.json")
KBHM = load_fixture("conditions/nws_kbhm.json")
GAUGES = load_fixture("conditions/nwps_gauges.json")
DETAIL = load_fixture("conditions/nwps_gauge_detail.json")
IEM_NOW = parse_datetime("2026-12-13T01:40:00Z")  # just after the sample's readings


@pytest.fixture(autouse=True)
def started(monkeypatch):
    """Fetches the map starts on demand, recorded instead of queued."""
    calls = []
    monkeypatch.setattr(conditions, "start_fetch", calls.append)
    return calls


@pytest.fixture
def bmx():
    # Around Birmingham: BHM and EET (Alabaster) are in; SEM, TCL and HSV are outside.
    box = MultiPolygon(Polygon.from_bbox((-87.3, 32.8, -86.3, 33.8)), srid=4326)
    conditions.mark_wanted("surface_obs")  # someone has the layers on
    conditions.mark_wanted("river_gauges")
    return Office.objects.create(
        code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True, is_primary=True,
        boundary=box,
    )  # fmt: skip


def test_iem_observations_inside_the_area(bmx):
    with respx.mock(base_url="https://mesonet.agron.iastate.edu") as iem:
        iem.get("/api/1/currents.json", params={"network": "AL_ASOS"}).respond(200, json=IEM)
        assert conditions.ingest_observations(now=IEM_NOW) == 2
    assert set(SurfaceObservation.objects.values_list("station", flat=True)) == {"BHM", "EET"}
    bhm = SurfaceObservation.objects.get(station="BHM")
    assert bhm.source == "iem" and bhm.raw.startswith("KBHM ")
    assert bhm.temp_f is not None and bhm.location.y == pytest.approx(33.565, abs=0.01)
    assert "2 stations from iem" in status.feeds()["surface_obs"]["detail"]


def test_old_readings_are_not_current(bmx):
    with respx.mock(base_url="https://mesonet.agron.iastate.edu") as iem:
        iem.get("/api/1/currents.json").respond(200, json=IEM)
        # Three hours later nothing in the sample is current: the fallback (NWS) is tried.
        with respx.mock(base_url="https://api.weather.gov", assert_all_called=False) as nws:
            nws.get("/stations").respond(500)
            assert conditions.ingest_observations(now=IEM_NOW + timedelta(hours=3)) == 0
    feed = status.feeds()["surface_obs"]
    assert not feed["ok"] and "iem: no current observations" in feed["detail"]


def test_falls_back_to_api_weather_gov(bmx):
    fresh = {**KBHM, "properties": {**KBHM["properties"], "timestamp": IEM_NOW.isoformat()}}
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__startswith="https://mesonet.agron.iastate.edu/").respond(503)
        mock.get("https://api.weather.gov/stations", params={"state": "AL"}).respond(
            200, json=STATIONS
        )
        mock.get("https://api.weather.gov/stations/KBHM/observations/latest").respond(
            200, json=fresh
        )
        mock.get("https://api.weather.gov/stations/KEET/observations/latest").respond(
            200, json={**fresh, "properties": {**fresh["properties"], "timestamp": None}}
        )
        assert conditions.ingest_observations(now=IEM_NOW) == 1
    bhm = SurfaceObservation.objects.get(station="BHM")  # "K" dropped, as IEM names it
    assert bhm.source == "nws"
    temp = KBHM["properties"]["temperature"]["value"]
    assert bhm.temp_f == pytest.approx(temp * 9 / 5 + 32, abs=0.1)
    assert "from nws (fallback" in status.feeds()["surface_obs"]["detail"]
    # Only 4-letter K/P/T stations: the school mesonet site 0483W was never asked for.


def test_obs_source_setting(bmx):
    assert conditions.config() == {"primary": "iem", "fallback": "nws"}
    conditions.save_config("nws", "")
    assert conditions.config() == {"primary": "nws", "fallback": ""}
    conditions.save_config("bogus", "nws")
    assert conditions.config()["primary"] == "iem"


def test_gauges_in_the_area_and_their_details(bmx):
    now = timezone.now()
    with respx.mock(base_url="https://api.water.noaa.gov/nwps/v1") as nwps:
        nwps.get("/gauges").respond(200, json=GAUGES)
        assert conditions.ingest_gauges(now=now) == len(GAUGES["gauges"])
        gauge = RiverGauge.objects.get(lid="CCSA1")
        assert gauge.observed_category == "no_flooding" and gauge.stage_unit == "ft"
        assert RiverGauge.objects.get(lid="BESA1").observed_category == "not_defined"
        detail = nwps.get("/gauges/CCSA1").respond(200, json=DETAIL)
        conditions.gauge_details(gauge, now=now)
        assert gauge.flood_stages == {"action": 465.5, "minor": 467, "moderate": 470, "major": 475}
        conditions.gauge_details(gauge, now=now + timedelta(hours=1))  # kept a day
        assert detail.call_count == 1
    assert "at or above action stage" in status.feeds()["river_gauges"]["detail"]


def test_map_endpoints_and_gauge_popup(client, bmx):
    with respx.mock(base_url="https://mesonet.agron.iastate.edu") as iem:
        iem.get("/api/1/currents.json").respond(200, json=IEM)
        conditions.ingest_observations(now=IEM_NOW)
    SurfaceObservation.objects.update(observed_at=timezone.now())
    stations = client.get("/map/obs/").json()["stations"]
    assert sorted(s["id"] for s in stations) == ["BHM", "EET"]
    assert {"t", "td", "dir", "kt", "gust", "vis", "raw"} <= set(stations[0])
    with respx.mock(base_url="https://api.water.noaa.gov/nwps/v1") as nwps:
        nwps.get("/gauges").respond(200, json=GAUGES)
        nwps.get("/gauges/CCSA1").respond(200, json=DETAIL)
        conditions.ingest_gauges()
        gauges = {g["id"]: g for g in client.get("/map/gauges/").json()["gauges"]}
        assert gauges["CCSA1"]["label"] == "No flooding" and gauges["CCSA1"]["color"] == "#00e000"
        assert gauges["CCSA1"]["url"] == "/gauges/CCSA1/"
        page = client.get("/gauges/CCSA1/").content.decode()
    assert "Flood stages" in page and "Major flooding" in page and "475" in page
    assert "https://water.noaa.gov/resources/hydrographs/ccsa1_hg.png" in page
    assert "https://water.noaa.gov/gauges/CCSA1" in page
    assert client.get("/gauges/NOPE1/").status_code == 404


def test_map_config_and_layers(client, bmx):
    page = client.get("/").content.decode()
    assert '"obsUrl": "/map/obs/"' in page and '"gaugesUrl": "/map/gauges/"' in page


@pytest.mark.urls("spotter.urls_admin")
def test_config_map_observation_sources(admin_client, settings):
    settings.SERVICE_ROLE = "admin"
    page = admin_client.get("/config/map/").content.decode()
    assert 'id="observations"' in page and 'name="fallback"' in page
    admin_client.post("/config/map/observations/", {"primary": "nws", "fallback": "iem"})
    assert conditions.config() == {"primary": "nws", "fallback": "iem"}
    polling = admin_client.get("/config/polling/").content.decode()
    assert "Surface observations" in polling and "River gauges" in polling


def test_not_fetched_until_someone_has_the_layer_on(client, started):
    box = MultiPolygon(Polygon.from_bbox((-87.3, 32.8, -86.3, 33.8)), srid=4326)
    Office.objects.create(code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True,
                          is_primary=True, boundary=box)  # fmt: skip
    with respx.mock() as nothing:  # no request may be made
        assert conditions.ingest_observations() == 0
        assert conditions.ingest_gauges() == 0
        assert not nothing.calls
    feeds = status.feeds()
    assert feeds["surface_obs"]["detail"] == feeds["river_gauges"]["detail"]
    assert feeds["surface_obs"]["detail"] == "Idle: no one has the layer on"
    # Turning the layer on starts a fetch at once, and the map is told to ask again.
    response = client.get("/map/obs/")
    assert response.json() == {"stations": [], "pending": True}
    assert response["Cache-Control"] == "no-store" and started == ["surface_obs"]
    assert client.get("/map/obs/").json()["pending"] is True  # still running: no second start
    assert started == ["surface_obs"]
    assert conditions.is_wanted("surface_obs") and not conditions.is_wanted("river_gauges")
    conditions._fetched("surface_obs", timezone.now())  # the fetch ran
    response = client.get("/map/obs/")
    assert response.json()["pending"] is False and response["Cache-Control"] == "max-age=60"
    client.get("/map/gauges/")
    assert started == ["surface_obs", "river_gauges"]


def test_a_gauge_with_no_reading(client, bmx):
    """Out of service: stage -999 and time "0001-01-01" mean no reading (that time crashed
    the pop-up, 2026-12-12)."""
    out = {
        "lid": "BYCF1", "name": "Brushy Creek near Bratt", "latitude": 33.3, "longitude": -86.8,
        "wfo": {"abbreviation": "BMX"},
        "status": {
            part: {"primary": -999, "primaryUnit": "", "secondary": -999, "secondaryUnit": "",
                   "floodCategory": "out_of_service", "validTime": "0001-01-01T00:00:00Z"}
            for part in ("observed", "forecast")
        },
    }  # fmt: skip
    with respx.mock(base_url="https://api.water.noaa.gov/nwps/v1") as nwps:
        nwps.get("/gauges").respond(200, json={"gauges": [out]})
        nwps.get("/gauges/BYCF1").respond(200, json={"flood": {"categories": {
            "minor": {"stage": -9999}, "major": {"stage": -9999}}}})  # fmt: skip
        assert conditions.ingest_gauges() == 1
        gauge = RiverGauge.objects.get(lid="BYCF1")
        assert gauge.observed_at is None and gauge.forecast_at is None
        assert gauge.observed_stage is None and gauge.observed_flow is None
        (row,) = client.get("/map/gauges/").json()["gauges"]
        assert row["at"] is None and row["fAt"] is None and row["label"] == "Out of service"
        page = client.get("/gauges/BYCF1/")
    assert page.status_code == 200
    text = page.content.decode()
    assert "No current reading" in text and "Out of service" in text and "Flood stages" not in text
