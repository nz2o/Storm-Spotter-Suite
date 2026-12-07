"""Live map on the home page: map data JSON, alert styling, active alerts panel."""

import json
from datetime import timedelta

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.utils import timezone

from apps.accounts.models import User
from apps.alerts.models import Alert, AlertVersion, EventType
from apps.core import mapdata
from apps.reports.models import HazardType, SpotterReport

pytestmark = pytest.mark.django_db

SQUARE = MultiPolygon(Polygon(((-87, 33), (-86, 33), (-86, 34), (-87, 34), (-87, 33))), srid=4326)


def make_alert(
    name, key, storm_based=True, expires_in=timedelta(hours=1), status="active", geom=SQUARE
):
    now = timezone.now()
    alert = Alert.objects.create(
        event_key=key,
        event_type=EventType.objects.get(name=name),
        status=status,
        area_desc="Jefferson, AL",
        headline=f"{name} issued",
        geom=geom,
        first_sent_at=now,
        last_sent_at=now,
        expires_at=now + expires_in,
    )
    raw = {"properties": {}}
    raw["geometry"] = json.loads(SQUARE.geojson) if storm_based else None
    version = AlertVersion.objects.create(
        alert=alert,
        sent_at=now,
        cap_id=key,
        message_type="Alert",
        raw=raw,
        content_sha256="0" * 64,
        received_at=now,
    )
    alert.latest_version = version
    alert.save(update_fields=["latest_version"])
    return alert


def make_report(hours_ago=1, **extra):
    user = User.objects.create_user(f"u{SpotterReport.objects.count()}", password=None)
    return SpotterReport.objects.create(
        hazard=HazardType.objects.get(code="hail"),
        magnitude="1.75",
        location=Point(-86.81, 33.52, srid=4326),
        location_source="device",
        observed_at=timezone.now() - timedelta(hours=hours_ago),
        reporter_callsign="KD4PAT",
        reporter_name="Pat Spotter",
        location_text="Hwy 31 & Main",
        notes="secret notes",
        **{"submitted_by": user, "moderation_status": "published", **extra},
    )


def test_map_data_alerts_styled_by_kind(client):
    make_alert("Tornado Warning", "A")
    make_alert("Tornado Watch", "B", storm_based=False)
    make_alert("Flood Advisory", "C", storm_based=False)
    make_alert("Severe Thunderstorm Warning", "D", status="cancelled")
    make_alert("Severe Thunderstorm Warning", "E", expires_in=timedelta(minutes=-5))
    make_alert("Severe Thunderstorm Warning", "F", geom=None)

    data = client.get("/map/data/").json()
    props = {f["properties"]["event"]: f["properties"] for f in data["alerts"]["features"]}
    assert set(props) == {"Tornado Warning", "Tornado Watch", "Flood Advisory"}
    tor, watch, adv = props["Tornado Warning"], props["Tornado Watch"], props["Flood Advisory"]
    assert tor["kind"] == "storm" and not tor["dashed"] and tor["weight"] == 3
    assert tor["color"] == EventType.objects.get(name="Tornado Warning").color_hex.upper()
    assert watch["kind"] == "watch" and watch["dashed"]
    assert adv["kind"] == "area" and adv["fillOpacity"] > tor["fillOpacity"]
    assert tor["reportUrl"] == f"/report/?alert={Alert.objects.get(event_key='A').pk}"
    assert data["alerts"]["features"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon")


def test_map_data_reports_window_and_privacy(client):
    make_report(hours_ago=1)
    make_report(hours_ago=5)
    make_report(hours_ago=1, moderation_status="pending", submitted_by=None)  # not published

    data = client.get("/map/data/?hours=3").json()
    assert data["reportHours"] == 3
    (feature,) = data["reports"]["features"]
    props = feature["properties"]
    assert props["label"] == "Hail" and props["magnitude"] == "1.75 in"
    assert props["color"] == "#00C000" and props["callsign"] == "KD4PAT"
    assert feature["geometry"]["coordinates"] == [-86.81, 33.52]
    body = json.dumps(data)
    assert "secret notes" not in body and "Pat Spotter" not in body

    assert len(client.get("/map/data/?hours=24").json()["reports"]["features"]) == 2
    # Unknown windows fall back to the default.
    assert client.get("/map/data/?hours=999").json()["reportHours"] == mapdata.DEFAULT_REPORT_HOURS
    assert client.get("/map/data/?hours=x").json()["reportHours"] == mapdata.DEFAULT_REPORT_HOURS


def test_home_page_has_map_and_panels(client):
    body = client.get("/").content.decode()
    assert 'id="live-map"' in body and "live-map.js" in body
    config = json.loads(
        body.split('id="map-config" type="application/json">')[1].split("</script>")[0]
    )
    assert config["dataUrl"] == "/map/data/"
    assert config["radarInfoUrl"] == "/map/radar/"
    assert [p["id"] for p in config["radarProducts"]] == [
        "mosaic",
        "N0B",
        "N0U",
        "N0S",
        "N0C",
        "N0X",
    ]
    assert [s[0] for s in config["radarSources"]] == ["auto", "l2", "iem", "noaa"]
    assert config["tileUrlDark"] == ""  # no dark tile server: darken the light tiles
    assert 60 in config["refreshSeconds"]


def test_alerts_panel_lists_active_alerts(client):
    alert = make_alert("Tornado Warning", "A")
    make_alert("Severe Thunderstorm Warning", "F", geom=None)
    body = client.get("/alerts/active/").content.decode()
    assert f'data-alert-id="{alert.pk}"' in body
    assert "TORNADO WARNING" in body.upper() and "no map shape" in body
    assert "Full text…" in body and f'data-report-detail="/alerts/{alert.pk}/"' in body
    assert "feed-chip" in body  # where the alert came from (NWS API / NWWS-OI)


def test_alerts_panel_empty(client):
    assert "No active alerts" in client.get("/alerts/active/").content.decode()


def test_report_features_carry_their_legend_group(client):
    make_report()
    feature = client.get("/map/data/").json()["reports"]["features"][0]
    assert feature["properties"]["group"] == "Hail"
