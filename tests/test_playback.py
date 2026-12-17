"""Map playback (FR-98, FR-99, FR-100; owner request 2026-12-16)."""

from datetime import UTC, datetime, timedelta

import pytest
import respx
from django.conf import settings
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone

from apps.alerts.models import Alert, AlertVersion, EventType, Office, Zone
from apps.core import playback

from .test_live_map import make_report
from .test_nets import person
from .test_report_feed import make_lsr

pytestmark = pytest.mark.django_db

BIG = MultiPolygon(Polygon(((-87, 33), (-86, 33), (-86, 34), (-87, 34), (-87, 33))), srid=4326)
SMALL = MultiPolygon(Polygon(((-87, 33), (-86.5, 33), (-86.5, 33.5), (-87, 33.5), (-87, 33))),
                     srid=4326)  # fmt: skip
T0 = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def m(minutes):
    return T0 + timedelta(minutes=minutes)


def alert(key, name="Tornado Warning", office=None, versions=()):
    """versions: (minutes, message_type, geom, expires minutes, vtec action)."""
    first = versions[0]
    a = Alert.objects.create(
        event_key=key, event_type=EventType.objects.get(name=name), office=office,
        area_desc="Jefferson, AL", headline=f"{name} issued", geom=first[2],
        first_sent_at=m(first[0]), last_sent_at=m(versions[-1][0]),
        expires_at=m(versions[-1][3]),
    )  # fmt: skip
    for n, (at, kind, geom, expires, action) in enumerate(versions):
        v = AlertVersion.objects.create(
            alert=a, sent_at=m(at), cap_id=f"{key}-{n}", message_type=kind, geom=geom,
            expires_at=m(expires), headline=f"{name} {action}",
            vtec=[f"/O.{action}.KBMX.TO.W.0042.000000T0000Z-000000T0000Z/"] if action else [],
            raw={"geometry": {"type": "Polygon"}} if geom is not None else {"geometry": None},
            content_sha256="0" * 64, received_at=m(at), affected_zones=["ALZ023"],
        )  # fmt: skip
        a.latest_version = v
    a.save()
    return a


def at(data, alert_id, minutes):
    """The interval of an alert in effect at T0 + minutes, or None."""
    when = m(minutes)
    for a in data["alerts"]:
        if a["id"] != alert_id:
            continue
        for iv in a["intervals"]:
            start = datetime.fromisoformat(iv["from"].replace("Z", "+00:00"))
            stop = datetime.fromisoformat(iv["to"].replace("Z", "+00:00")) if iv["to"] else None
            if start <= when and (stop is None or when < stop):
                return iv
    return None


def test_warning_issued_extended_then_cancelled():
    w = alert("KBMX.TO.W.0042.2026", versions=[
        (0, "Alert", BIG, 45, "NEW"),
        (20, "Update", SMALL, 60, "CON"),
        (40, "Cancel", SMALL, 60, "CAN"),
    ])  # fmt: skip
    data = playback.alert_intervals(m(-30), m(90))
    assert at(data, w.pk, -5) is None
    first, second = at(data, w.pk, 5), at(data, w.pk, 30)
    assert first and second and first["g"] != second["g"]  # the polygon in effect changed
    assert first["headline"] == "Tornado Warning NEW" and second["expires"].endswith("19:00:00Z")
    assert at(data, w.pk, 41) is None  # cancelled at 40
    assert set(data["geometries"]) == {first["g"], second["g"]}
    style = next(a for a in data["alerts"] if a["id"] == w.pk)
    assert style["kind"] == "storm" and style["event"] == "Tornado Warning"


def test_expiry_vtec_and_window():
    w = alert("KBMX.SV.W.0001.2026", name="Severe Thunderstorm Warning",
              versions=[(0, "Alert", BIG, 30, "NEW")])  # fmt: skip
    data = playback.alert_intervals(m(-10), m(60))
    assert at(data, w.pk, 29) and at(data, w.pk, 31) is None  # expired at 30
    assert playback.alert_intervals(m(40), m(60))["alerts"] == []  # outside the window
    upgraded = alert("KBMX.SV.W.0002.2026", name="Severe Thunderstorm Warning", versions=[
        (0, "Alert", BIG, 45, "NEW"), (10, "Update", BIG, 45, "UPG"),
    ])  # fmt: skip
    data = playback.alert_intervals(m(-10), m(60))
    assert at(data, upgraded.pk, 5) and at(data, upgraded.pk, 15) is None
    # The same polygon in a row is one interval.
    same = alert("KBMX.SV.W.0003.2026", name="Severe Thunderstorm Warning", versions=[
        (0, "Alert", BIG, 45, "NEW"), (10, "Update", BIG, 45, "CON"),
    ])  # fmt: skip
    data = playback.alert_intervals(m(-10), m(60))
    ivs = next(a for a in data["alerts"] if a["id"] == same.pk)["intervals"]
    assert len(ivs) == 1 and ivs[0]["to"].endswith("18:45:00Z")


def test_zone_alert_without_polygon_uses_its_zones():
    Zone.objects.create(ugc="ALZ023", name="Jefferson", zone_type="forecast", geom=BIG)
    a = alert("urn:adv-1", name="Wind Advisory", versions=[(0, "Alert", None, 120, "")])
    data = playback.alert_intervals(m(-10), m(60))
    iv = at(data, a.pk, 30)
    assert iv and data["geometries"][iv["g"]]["type"] in ("Polygon", "MultiPolygon")
    assert next(x for x in data["alerts"] if x["id"] == a.pk)["kind"] == "area"


def test_offices_not_selected_are_left_out():
    office = Office.objects.create(code="FFC", name="Peachtree City", is_selected=False)
    alert("KFFC.TO.W.0001.2026", office=office, versions=[(0, "Alert", BIG, 30, "NEW")])
    assert playback.alert_intervals(m(-10), m(60))["alerts"] == []


def test_reports_in_the_window():
    now = timezone.now()
    make_report(hours_ago=2)
    make_report(hours_ago=30)  # before the window
    make_lsr("TORNADO", hours_ago=3)
    data = playback.reports(now - timedelta(hours=5), now - timedelta(hours=1))
    kinds = sorted(f["properties"]["kind"] for f in data["features"])
    assert kinds == ["lsr", "spotter"]
    observed = [f["properties"]["observed"] for f in data["features"]]
    assert observed == sorted(observed)  # oldest first, for playing forward


def test_window_limits():
    now = datetime.now(UTC)
    with pytest.raises(playback.PlaybackProblem, match="at most 24 hours"):
        playback.window(now - timedelta(hours=30), now)
    with pytest.raises(playback.PlaybackProblem, match="at most 30 days"):
        playback.window(now - timedelta(days=40), now - timedelta(days=40) + timedelta(hours=1))
    with pytest.raises(playback.PlaybackProblem):
        playback.window(now, now - timedelta(hours=1))
    start, end = playback.window(now - timedelta(hours=2), now + timedelta(hours=1))
    assert end <= datetime.now(UTC)  # no future
    playback.save(max_hours=48, max_days=0)
    playback.window(now - timedelta(days=400), now - timedelta(days=400) + timedelta(hours=40))


def test_mosaic_frames():
    data = playback.radar_frames("mosaic", "", m(2), m(31))
    assert data["source"] == "iem" and [f["time"][11:16] for f in data["frames"]] == [
        "18:05", "18:10", "18:15", "18:20", "18:25", "18:30"]  # fmt: skip
    assert "ridge::USCOMP-N0Q-202612101805/{z}/{x}/{y}.png" in data["frames"][0]["url"]
    playback.save(radar="l2")
    assert "error" in playback.radar_frames("mosaic", "", m(0), m(30))  # Level II has no mosaic
    playback.save(radar="off")
    assert "error" in playback.radar_frames("mosaic", "", m(0), m(30))


@pytest.fixture
def sites(monkeypatch):
    from apps.alerts import radar

    monkeypatch.setattr(radar, "radar_sites", lambda: [{"id": "BMX", "lat": 33.17, "lon": -86.77}])


def test_single_radar_from_iem_then_level2(sites):
    info = settings.RADAR_INFO_BASE
    l2 = settings.LEVEL2_ARCHIVE_BASE
    scans = {"scans": [{"ts": f"2026-12-10T18:{mm:02d}Z"} for mm in (1, 3, 6, 8, 11, 13)]}
    listing = (
        "".join(
            f"<Key>2026/12/10/KBMX/KBMX20261210_18{mm:02d}00_V06</Key>" for mm in (0, 5, 10, 20)
        )
        + "<Key>2026/12/10/KBMX/KBMX20261210_180000_V06_MDM</Key>"
    )
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{info}/json/radar.py").respond(json=scans)
        data = playback.radar_frames("N0B", "BMX", m(0), m(15))
        assert data["source"] == "iem"
        # Thinned to one per (step - 30 s): 18:01, 18:06, 18:11.
        assert [f["time"][11:16] for f in data["frames"]] == ["18:01", "18:06", "18:11"]
        assert "ridge::BMX-N0B-202612101801/" in data["frames"][0]["url"]
        # IEM down: NOAA's Level II archive, at most one volume per 10 minutes.
        mock.get(f"{info}/json/radar.py").respond(500)
        mock.get(f"{l2}/").respond(text=f"<ListBucketResult>{listing}</ListBucketResult>")
        data = playback.radar_frames("N0B", "BMX", m(0), m(25))
        assert data["source"] == "l2"
        assert [f["time"][11:16] for f in data["frames"]] == ["18:00", "18:10", "18:20"]
        assert "/map/radar/l2/BMX/20261210-180000/REF/{z}/{x}/{y}.png" in data["frames"][0]["url"]
        assert "key=2026/12/10/KBMX/KBMX20261210_180000_V06" in data["frames"][0]["prepare"]
        # Correlation coefficient: Level II only.
        assert playback.radar_frames("N0C", "BMX", m(0), m(25))["source"] == "l2"


def test_endpoint(client, sites):
    url = "/map/playback/"
    start, end = timezone.now() - timedelta(hours=3), timezone.now() - timedelta(hours=1)
    params = {"start": start.isoformat(), "end": end.isoformat(), "product": "mosaic"}
    assert client.get(url, params).status_code == 403  # signed in only
    client.force_login(person("pat", "KD4PAT"))
    make_report(hours_ago=2)
    data = client.get(url, params).json()
    assert data["radar"]["frames"] and len(data["reports"]["features"]) == 1
    assert {"alerts", "geometries", "start", "end"} <= set(data)
    bad = client.get(url, {**params, "start": (start - timedelta(hours=30)).isoformat()})
    assert bad.status_code == 400 and "at most" in bad.json()["error"]
    # The home map offers it to signed-in people.
    page = client.get("/").content.decode()
    assert '"playback"' in page and '"maxHours": 24' in page
    assert (
        client.get(
            "/map/playback/l2/", {"site": "BMX", "key": "../etc", "moment": "REF"}
        ).status_code
        == 404
    )


@pytest.mark.urls("spotter.urls_admin")
def test_config_saves(admin_client):
    page = admin_client.get("/config/map/").content.decode()
    assert 'id="playback"' in page
    admin_client.post("/config/map/playback/", {"max_hours": "12", "max_days": "7",
                                                "radar": "iem", "step": "10"})  # fmt: skip
    cfg = playback.get()
    assert (cfg["max_hours"], cfg["max_days"], cfg["radar"], cfg["step"]) == (12, 7, "iem", 10)
    admin_client.post("/config/map/playback/", {"max_hours": "99", "radar": "nope"})
    cfg = playback.get()
    assert cfg["max_hours"] == 24 and cfg["radar"] == "iem_l2"  # unknown values: the defaults
