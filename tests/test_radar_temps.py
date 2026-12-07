"""Radar under alert polygons and city temperatures for heat/cold alerts."""

import io
from datetime import UTC, datetime, timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Point
from PIL import Image

from apps.alerts import radar, temps
from apps.alerts.nws import NWSClient
from apps.slack import blocks, maps
from tests.conftest import load_fixture

IEM = "https://mesonet.agron.iastate.edu"
BIRMINGHAM = Point(-86.75, 33.56, srid=4326)
NOW = datetime(2026, 11, 30, 0, 5, tzinfo=UTC)  # just after the fixtures' scans
CAPS = (
    '<WMS_Capabilities><Layer><Dimension name="time" default="2026-11-30T00:02:00Z" '
    'units="ISO8601">2026-11-30T00:02:00Z</Dimension></Layer></WMS_Capabilities>'
)


def area(point=BIRMINGHAM, size=0.3):
    return MultiPolygon(point.buffer(size), srid=4326)


@pytest.fixture
def iem():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{IEM}/json/radar.py", params={"operation": "available"}).respond(
            200, json=load_fixture("radar/iem_radars.json")
        )
        mock.get(f"{IEM}/json/radar.py", params={"operation": "list"}).respond(
            200, json=load_fixture("radar/iem_scans_BMX_N0S.json")
        )
        mock.get(f"{IEM}/data/gis/images/4326/USCOMP/n0q_0.json").respond(
            200, json=load_fixture("radar/iem_n0q_mosaic.json")
        )
        mock.get(url__regex=r"https://opengeo\.ncep\.noaa\.gov/.*GetCapabilities").respond(
            200, text=CAPS
        )
        yield mock


# --- radar choice -------------------------------------------------------------------------


def test_nearest_site_is_birmingham(iem):
    assert radar.nearest_site(BIRMINGHAM)["id"] == "BMX"


@pytest.mark.parametrize(
    ("event", "storm_based", "expect"),
    [
        ("Tornado Warning", True, "ridge::BMX-N0S-0"),
        ("Tornado Watch", False, "ridge::BMX-N0S-0"),  # tornado-related -> SRV
        ("Severe Thunderstorm Warning", True, "ridge::BMX-N0B-0"),
        ("Severe Thunderstorm Watch", False, "nexrad-n0q-900913"),  # SPC watch: mosaic
        ("Wind Advisory", False, "nexrad-n0q-900913"),
    ],
)
def test_radar_product_choice(iem, event, storm_based, expect):
    layer = radar.radar_layer(event, storm_based, area(), now=NOW)
    assert expect in layer.tile_url and "{z}/{x}/{y}" in layer.tile_url
    assert "opengeo.ncep.noaa.gov" in layer.fallback.tile_url  # if IEM's tiles don't come


def test_captions_carry_scan_time(iem):
    assert radar.radar_layer("Tornado Warning", True, area(), now=NOW).caption == (
        "KBMX storm-relative velocity 23:59Z"
    )
    assert radar.radar_layer("Wind Advisory", False, area(), now=NOW).caption == (
        "Radar mosaic, base reflectivity 00:00Z"
    )


def test_iem_behind_uses_the_nws_geoserver(iem):
    later = NOW + timedelta(minutes=30)  # IEM's newest scan is now 30 min old
    tornado = radar.radar_layer("Tornado Warning", True, area(), now=later)
    assert "kbmx/ows?service=WMS" in tornado.tile_url and "layers=kbmx_sr_bvel" in tornado.tile_url
    assert "{bbox}" in tornado.tile_url and tornado.fallback is None
    assert tornado.caption == "KBMX base velocity 00:02Z"  # no storm-relative there
    assert tornado.attribution.startswith("Radar: NOAA / NWS")
    mosaic = radar.radar_layer("Wind Advisory", False, area(), now=later)
    assert "layers=conus_bref_qcd" in mosaic.tile_url
    assert mosaic.caption.startswith("Radar mosaic (MRMS)")


def test_iem_down_uses_the_built_in_site_list(monkeypatch):
    def down(path, params=None):
        raise radar.httpx.ConnectError("down")

    monkeypatch.setattr(radar, "_get_json", down)
    monkeypatch.setattr(radar, "cached_json", lambda key, ttl, produce: produce())
    sites = radar.radar_sites()
    assert len(sites) > 150 and {"BMX", "JUA", "HKI"} <= {s["id"] for s in sites}
    assert radar.icao("BMX") == "KBMX" and radar.icao("JUA") == "TJUA"
    assert radar.icao("HKI") == "PHKI" and radar.icao("ODN") == "RODN"


def test_heat_and_cold_get_no_radar(iem):
    assert radar.radar_layer("Extreme Cold Warning", False, area()) is None
    assert radar.radar_layer("Heat Advisory", False, area()) is None


# --- city temperatures --------------------------------------------------------------------


def test_kind_and_conversion():
    assert temps.kind("Extreme Heat Warning") == "heat"
    assert temps.kind("Cold Weather Advisory") == "cold"
    assert temps.kind("Tornado Warning") is None
    assert (temps.c_to_f(18), temps.c_to_f(-10), temps.c_to_f(None)) == (64, 14, None)


def test_forecast_extremes_from_real_periods():
    periods = load_fixture("radar/forecast_BMX.json")["properties"]["periods"]
    # Fixture: Tonight 42 (night), Monday 52 (day)
    assert temps.forecast_extreme(periods, heat=True) == 52
    assert temps.forecast_extreme(periods, heat=False) == 42


@pytest.fixture
def nws():
    with respx.mock(base_url="https://api.weather.gov", assert_all_called=False) as mock:
        mock.get(url__regex=r"/zones/forecast/ALZ024/stations$").respond(
            200, json=load_fixture("radar/zone_ALZ024_stations.json")
        )
        mock.get(url__regex=r"/stations/\w+/observations/latest$").respond(
            200, json=load_fixture("radar/obs_KBHM.json")
        )
        mock.get(url__regex=r"/points/").respond(200, json=load_fixture("radar/points_BHM.json"))
        mock.get(url__regex=r"/gridpoints/.*/forecast$").respond(
            200, json=load_fixture("radar/forecast_BMX.json")
        )
        yield mock


@pytest.mark.django_db
def test_candidate_cities_keep_nearby_airports_only(nws):
    cities = temps.candidate_cities(area(size=0.5), ["ALZ024"], NWSClient())
    names = {c["city"] for c in cities}
    assert "Birmingham" in names
    assert not names & {"Atlanta", "Memphis", "Nashville", "Jackson"}


@pytest.mark.django_db
def test_city_temperatures_now_and_forecast(nws):
    observed = datetime.fromisoformat(
        load_fixture("radar/obs_KBHM.json")["properties"]["timestamp"]
    )
    rows = temps.city_temperatures(
        "Extreme Cold Warning",
        area(size=0.5),
        ["ALZ024"],
        NWSClient(),
        now=observed + timedelta(minutes=10),
    )
    birmingham = next(r for r in rows if r["city"] == "Birmingham")
    celsius = load_fixture("radar/obs_KBHM.json")["properties"]["temperature"]["value"]
    expected = temps.c_to_f(celsius)
    assert birmingham["now_f"] == expected and birmingham["forecast_f"] == 42  # low tonight 42
    assert temps.label(birmingham) == f"Birmingham {expected}°F · Low 42"
    stale = temps.city_temperatures(
        "Extreme Cold Warning",
        area(size=0.5),
        ["ALZ024"],
        NWSClient(),
        now=observed + timedelta(hours=5),
    )
    assert all(r["now_f"] is None for r in stale)  # old observation not shown as "now"


def test_conditions_text_in_post():
    rows = [
        {"city": "Birmingham", "now_f": 98, "index_f": 107, "forecast_f": 101, "kind": "heat"},
        {"city": "Tuscaloosa", "now_f": None, "index_f": None, "forecast_f": 100, "kind": "heat"},
    ]
    assert blocks.temperatures_text(rows) == (
        "*Current conditions:* Birmingham 98°F (heat index 107°F, forecast high 101°F) · "
        "Tuscaloosa n/a now (forecast high 100°F)"
    )
    assert blocks.temperatures_text([]) == ""


# --- compositing --------------------------------------------------------------------------


@pytest.fixture
def offline_base(monkeypatch):
    """Base map = flat grey instead of fetching OSM tiles (staticmap uses requests)."""
    import staticmap

    def grey(self, image):
        image.paste((200, 200, 200), (0, 0, image.size[0], image.size[1]))

    monkeypatch.setattr(staticmap.StaticMap, "_draw_base_layer", grey)


def red_tile():
    buffer = io.BytesIO()
    Image.new("RGBA", (256, 256), (255, 0, 0, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def render(layer):
    png = maps.render_alert_png(area(), "Severe Thunderstorm Warning", True, None, radar=layer)
    return Image.open(io.BytesIO(png)).convert("RGB")


def test_radar_shows_through_under_the_polygon(offline_base):
    layer = radar.RadarLayer(
        "https://tiles.example/{z}/{x}/{y}.png", "KBMX base reflectivity 23:59Z"
    )
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__regex=r"https://tiles\.example/").respond(200, content=red_tile())
        image = render(layer)
    centre = image.getpixel((400, 250))  # inside the polygon
    assert centre[0] > 180 and centre[1] < 120  # radar red dominates under the light fill
    corner = image.getpixel((14, image.height - 14))  # caption box
    assert max(corner) < 80


def test_radar_falls_back_when_no_tile_comes(offline_base):
    noaa = radar.RadarLayer(
        "https://wms.example/ows?bbox={bbox}&width=256", "KBMX reflectivity", "Radar: NOAA"
    )
    layer = radar.RadarLayer("https://tiles.example/{z}/{x}/{y}.png", "x", fallback=noaa)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__regex=r"https://tiles\.example/").respond(503)
        wms = mock.get(url__regex=r"https://wms\.example/").respond(200, content=red_tile())
        image = render(layer)
    assert wms.called
    bbox = wms.calls[0].request.url.params["bbox"].split(",")
    assert len(bbox) == 4 and float(bbox[0]) < float(bbox[2])  # Web Mercator metres
    assert image.getpixel((400, 250))[0] > 180  # the fallback's radar is drawn


def test_radar_failure_still_renders_a_map(offline_base):
    layer = radar.RadarLayer("https://tiles.example/{z}/{x}/{y}.png", "x")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__regex=r"https://tiles\.example/").respond(503)
        image = render(layer)
    assert image.size == (maps.WIDTH, maps.HEIGHT)
    assert image.getpixel((400, 250))[0] < 230  # just the base + polygon


def test_temperature_labels_drawn(offline_base):
    rows = [{"city": "Birmingham", "lon": -86.75, "lat": 33.56, "now_f": 9, "index_f": -5,
             "forecast_f": 2, "kind": "cold", "observed_at": None}]  # fmt: skip
    png = maps.render_alert_png(area(), "Extreme Cold Warning", False, None, temps=rows)
    assert Image.open(io.BytesIO(png)).size == (maps.WIDTH, maps.HEIGHT)


@pytest.mark.parametrize(
    ("name", "city"),
    [
        ("Birmingham, Birmingham International Airport", "Birmingham"),
        ("Tuscaloosa Regional Airport", "Tuscaloosa"),
        ("Anniston Metro Airport", "Anniston"),
        ("Memphis International Airport", "Memphis"),
        ("Alabaster, Shelby County Airport", "Alabaster"),
        ("Huntsville, Huntsville International / Jones Field", "Huntsville"),
    ],
)
def test_city_name_from_station_name(name, city):
    assert temps.city_name(name) == city


def test_temperature_labels_do_not_overlap(offline_base, monkeypatch):
    drawn = []
    real_text = __import__("PIL.ImageDraw", fromlist=["ImageDraw"]).ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        if "°F" in str(text):
            drawn.append((xy, text))
        return real_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr("PIL.ImageDraw.ImageDraw.text", record)

    def city(name, lon, lat, now_f, low):
        return {"city": name, "lon": lon, "lat": lat, "now_f": now_f, "index_f": None,
                "forecast_f": low, "kind": "cold"}  # fmt: skip

    rows = [  # two cities almost on top of each other, plus one apart
        city("Birmingham", -86.75, 33.56, 9, 2),
        city("Homewood", -86.76, 33.55, 9, 2),
        city("Tuscaloosa", -87.6, 33.2, 11, 4),
    ]
    maps.render_alert_png(area(size=0.9), "Extreme Cold Warning", False, None, temps=rows)
    assert len(drawn) == 3  # all placed (the close pair on opposite sides)
    xs = sorted(xy[0] for xy, _ in drawn)
    assert len(set(xs)) == 3


# --- per-event-type map mode (Config -> Event types) ---------------------------------------


@pytest.mark.django_db
def test_freeze_warning_gets_temperatures_not_radar(iem):
    from apps.alerts.models import EventType

    freeze = EventType.objects.get(name="Freeze Warning")
    assert temps.kind(freeze) == "cold"
    assert radar.radar_layer(freeze, False, area()) is None


@pytest.mark.django_db
def test_map_mode_setting_overrides_defaults(iem):
    from apps.alerts.models import EventType

    advisory = EventType.objects.get(name="Wind Advisory")
    assert radar.radar_layer(advisory, False, area(), now=NOW) is not None  # auto -> mosaic
    advisory.map_mode = "plain"
    assert radar.radar_layer(advisory, False, area()) is None and temps.kind(advisory) is None
    advisory.map_mode = "heat"
    assert temps.kind(advisory) == "heat" and radar.radar_layer(advisory, False, area()) is None
    freeze = EventType.objects.get(name="Freeze Warning")
    freeze.map_mode = "auto"  # admin chose radar for freezes
    assert temps.kind(freeze) is None
    assert radar.radar_layer(freeze, False, area(), now=NOW) is not None


def test_name_only_fallback_still_knows_freeze():
    assert temps.kind("Freeze Warning") == "cold" and temps.kind("Frost Advisory") == "cold"
