"""Live map: alerts beyond the selected CWAs (map only) and the SPC outlook / MD layers
(owner request 2026-12-06)."""

import copy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from apps.alerts import wide
from apps.alerts.models import Alert, SpcProduct
from apps.core import mapdata
from tests.test_ingest_relay import api, features, offices, poll, serve  # noqa: F401
from tests.test_spc import day1_layers

pytestmark = pytest.mark.django_db
WHEN = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)  # the fixture alerts are in effect
JS = Path(__file__).resolve().parents[1] / "src" / "static" / "js" / "live-map.js"


def alerts_url(api):  # noqa: F811
    return str([c for c in api.calls if "/alerts/active" in str(c.request.url)][-1].request.url)


def wide_events(bbox=None):
    return [f["properties"]["event"] for f in wide.features_for(bbox, now=WHEN)]


def test_default_reach_is_the_selected_cwas_only(offices, api):  # noqa: F811
    serve(api, features())
    poll(WHEN)
    assert wide.reach() == "cwas"
    assert "area" in alerts_url(api)
    payload = mapdata.map_payload(now=WHEN)
    assert payload["alertReach"] == "cwas" and payload["wideAlerts"]["features"] == []


def test_nationwide_reach_draws_other_offices_but_never_stores_or_relays_them(
    offices,  # noqa: F811
    api,  # noqa: F811
):
    wide.set_reach("national")
    route = api.get("/alerts/active").respond(200, json=features(), headers={"etag": 'W/"n"'})
    changes = poll(WHEN)
    assert "area" not in str(route.calls.last.request.url)  # one request, whole country
    assert len(changes) == 3  # Slack / history: the selected CWAs only, as before
    assert not Alert.objects.filter(office_id="MFR").exists()
    assert wide_events() == ["Wind Advisory"]  # MFR's (zone shapes fetched for it)
    feature = wide.features_for(now=WHEN)[0]
    assert feature["properties"]["wide"] is True and feature["properties"]["office"] == "MFR"
    west, south, east, north = feature["bbox"]
    assert wide_events((west - 1, south - 1, east + 1, north + 1)) == ["Wind Advisory"]
    assert wide_events((0, 0, 1, 1)) == []  # not in view: not sent
    later = datetime(2026, 12, 2, tzinfo=UTC)
    assert wide.features_for(now=later) == []  # ended

    payload = mapdata.map_payload(now=WHEN, bbox=(-180, -90, 180, 90))
    assert payload["alertReach"] == "national"
    assert [f["properties"]["office"] for f in payload["wideAlerts"]["features"]] == ["MFR"]
    assert {f["properties"]["office"] for f in payload["alerts"]["features"]} <= {
        "MLB",
        "JAN",
        "PSR",
    }


def test_states_reach_uses_the_same_request(offices, api):  # noqa: F811
    wide.set_reach("states")
    serve(api, features())
    poll(WHEN)
    assert "area" in alerts_url(api)
    assert wide_events() == ["Wind Advisory"]


def test_zone_shapes_are_fetched_a_few_per_poll(offices, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wide, "ZONE_FETCHES_PER_POLL", 1)
    wide.set_reach("national")
    serve(api, features())
    poll(WHEN)
    zone_calls = [c for c in api.calls if "/zones/" in str(c.request.url)]
    assert zone_calls  # the selected CWAs' own alerts fetch theirs as before
    snapshot = wide._load()
    # MFR's advisory needs 2 zone shapes: one fetched this poll, one waiting.
    assert snapshot["waiting_zones"] >= 1
    poll(WHEN)  # same response again: the rest comes in
    assert wide._load()["waiting_zones"] == 0
    assert wide_events() == ["Wind Advisory"]


def test_superseded_messages_are_left_out(offices, api):  # noqa: F811
    wide.set_reach("national")
    payload = features()
    mfr = next(f for f in payload["features"] if f["properties"]["senderName"].endswith("OR"))
    newer = copy.deepcopy(mfr)
    newer["properties"]["id"] += ".2"
    newer["properties"]["references"] = [{"identifier": mfr["properties"]["id"]}]
    newer["properties"]["parameters"]["NWSheadline"] = ["UPDATED"]
    payload["features"].append(newer)
    serve(api, payload)
    poll(WHEN)
    poll(WHEN)
    headlines = [f["properties"]["headline"] for f in wide.features_for(now=WHEN)]
    assert headlines == ["UPDATED"]


def test_back_to_cwas_clears_the_map_snapshot(offices, api):  # noqa: F811
    wide.set_reach("national")
    serve(api, features())
    poll(WHEN)
    assert wide_events()
    wide.set_reach("cwas")
    assert wide_events() == []


@pytest.mark.urls("spotter.urls_admin")
def test_config_cwas_sets_the_reach(client, admin_user, settings):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    page = client.get("/config/cwas/").content.decode()
    assert "Alerts on the live map" in page and 'value="cwas" checked' in page
    client.post("/config/cwas/map-reach/", {"reach": "national"})
    assert wide.reach() == "national"
    client.post("/config/cwas/map-reach/", {"reach": "bogus"})
    assert wide.reach() == "national"


# --- SPC layer ------------------------------------------------------------------------------


def _day1(issued):
    return SpcProduct.objects.create(
        kind="D1",
        series_key=f"D1-{issued:%H%M}",
        issued_at=issued,
        valid_from=issued,
        valid_to=datetime(2099, 1, 1, tzinfo=UTC),
        raw=day1_layers(),
        source_url="https://www.spc.noaa.gov/products/outlook/day1otlk.html",
        received_at=issued,
    )


def test_spc_layer_serves_the_latest_issuance_in_spc_colours(client):
    _day1(datetime(2026, 12, 6, 1, 0, tzinfo=UTC))
    newest = _day1(datetime(2026, 12, 6, 6, 0, tzinfo=UTC))
    data = client.get("/map/spc/", {"view": "D1:cat"}).json()
    assert data["label"] == "Day 1 categorical"
    assert data["product"]["issued"].startswith("2026-12-06T06:00")
    labels = [f["properties"]["label"] for f in data["features"]]
    assert labels == ["TSTM", "MRGL"]  # lowest risk first, so higher ones draw on top
    assert all(f["properties"]["fill"].startswith("#") for f in data["features"])
    assert mapdata.current_spc("D1").pk == newest.pk
    assert client.get("/map/spc/", {"view": "nope"}).status_code == 400
    empty = client.get("/map/spc/", {"view": "D3:cat"}).json()
    assert empty["product"] is None and empty["features"] == []


def test_spc_mds_view(client):
    from django.contrib.gis.geos import MultiPolygon, Polygon

    SpcProduct.objects.create(
        kind="MD",
        series_key="MD-2500",
        md_number=2500,
        issued_at=datetime(2026, 12, 6, 5, 0, tzinfo=UTC),
        valid_to=datetime(2099, 1, 1, tzinfo=UTC),
        geom=MultiPolygon(Polygon(((-88, 33), (-86, 33), (-86, 35), (-88, 33))), srid=4326),
        details={"concerning": "Severe potential", "watch_probability": 40},
        raw={},
        source_url="https://www.spc.noaa.gov/products/md/md2500.html",
        received_at=datetime(2026, 12, 6, 5, 0, tzinfo=UTC),
    )
    data = client.get("/map/spc/", {"view": "md"}).json()
    (md,) = data["features"]
    assert md["properties"]["number"] == 2500 and md["properties"]["watch"] == 40


def test_map_config_and_script_wire_the_new_layers(client):
    page = client.get("/").content.decode()
    assert '"spcUrl": "/map/spc/"' in page and '"D1:cat"' in page
    script = JS.read_text()
    for needle in ("bbox=", "loadSpc", "loadMds", "inView", "fitControls", "p.wide"):
        assert needle in script, needle


def test_zone_shapes_use_the_alerts_own_urls_and_survive_long_names():
    """Marine zone names can pass 100 characters; that used to abort every later fetch.
    The alert's affectedZones URL is used, so a marine zone is one request, not five."""
    import httpx
    import respx

    from apps.alerts.models import Zone
    from apps.alerts.nws import NWSClient
    from apps.alerts.offices import ensure_zone_geometries, zone_paths_from
    from tests.test_ingest_relay import API, SQUARE

    props = {
        "affectedZones": [
            f"{API}/zones/marine/AMZ250",
            f"{API}/zones/forecast/ALZ011",
        ]
    }
    paths = zone_paths_from(props)
    assert paths == {"AMZ250": "/zones/marine/AMZ250", "ALZ011": "/zones/forecast/ALZ011"}

    def shape(name):
        return httpx.Response(
            200,
            json={
                "properties": {"name": name, "type": "marine", "cwa": ["ILM"]},
                "geometry": SQUARE,
            },
        )

    with respx.mock(base_url=API, assert_all_called=False) as mock:
        marine = mock.get("/zones/marine/AMZ250").mock(return_value=shape("Coastal waters " * 12))
        mock.get("/zones/forecast/ALZ011").mock(return_value=shape("Jefferson"))
        ensure_zone_geometries(["AMZ250", "ALZ011"], NWSClient(), paths)
    assert marine.call_count == 1
    assert Zone.objects.get(ugc="AMZ250").geom is not None
    assert len(Zone.objects.get(ugc="AMZ250").name) == 100
    assert Zone.objects.get(ugc="ALZ011").geom is not None
