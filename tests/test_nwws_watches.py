"""Watches and advisories from NWWS-OI, and events split over several segments (owner request
2026-12-27: what NWWS-OI can carry, it should)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon

from apps.alerts import nwws
from apps.alerts.ingest import process_feature
from apps.alerts.models import Alert, AlertVersion, Office, Zone
from apps.slack import relay
from apps.slack.decide import Action
from tests.test_ingest_relay import bot  # noqa: F401

pytestmark = pytest.mark.django_db

ISSUED = datetime(2026, 12, 27, 16, 6, tzinfo=UTC)


@pytest.fixture(autouse=True)
def classic_cards(monkeypatch):
    from apps.slack import cards

    monkeypatch.setattr(cards, "get", lambda: {**cards.DEFAULTS, "layout": "classic"})


def _square(x, y):
    return MultiPolygon(Polygon.from_bbox((x, y, x + 0.5, y + 0.5)), srid=4326)


@pytest.fixture
def mrx():
    office = Office.objects.create(code="MRX", name="Morristown", states=["TN"], is_selected=True)
    for i, ugc in enumerate(["TNZ012", "TNZ013", "TNZ014", "TNZ015"]):
        Zone.objects.create(
            ugc=ugc,
            name=f"Zone {ugc[-2:]}",
            zone_type="forecast",
            state="TN",
            cwa="MRX",
            geom=_square(-84 + i, 36),
        )
    return office


WSW = """
WWUS44 KMRX 271606
WSWMRX

Winter Weather Message
National Weather Service Morristown TN
1106 AM EST Sun Dec 27 2026

TNZ012-013-280000-
/O.NEW.KMRX.WW.Y.0010.261227T1800Z-261228T1200Z/
Zone 12-Zone 13-
1106 AM EST Sun Dec 27 2026

...WINTER WEATHER ADVISORY IN EFFECT FROM 1 PM THIS AFTERNOON TO
7 AM EST MONDAY...

* WHAT...Snow expected. Total snow accumulations of 1 to 2 inches.

* WHERE...Zone 12 and Zone 13.

PRECAUTIONARY/PREPAREDNESS ACTIONS...

Slow down and use caution while traveling.

&&

$$

TNZ014-015-280000-
/O.NEW.KMRX.WW.Y.0010.261227T1800Z-261228T1200Z/
Zone 14-Zone 15-
1106 AM EST Sun Dec 27 2026

...WINTER WEATHER ADVISORY IN EFFECT FROM 1 PM THIS AFTERNOON TO
7 AM EST MONDAY...

* WHAT...Snow expected. Total snow accumulations of 2 to 4 inches,
  up to 6 inches on the highest peaks.

* WHERE...Zone 14 and Zone 15.

$$
"""
META = {"awipsid": "WSWMRX", "issue": "2026-12-27T16:06:00Z", "id": "777.1", "cccc": "KMRX"}


def take(text=WSW, meta=META, now=None):
    return nwws.ingest_product(text, meta, client=None, now=now or ISSUED + timedelta(seconds=5))


def api_segment(n, zones, vtec, sent=ISSUED, message_type="Alert"):
    """One api.weather.gov CAP message: the API sends one per segment, same sent time."""
    return {
        "id": f"urn:oid:2.49.0.1.840.0.seg.{n}",
        "type": "Feature",
        "geometry": None,
        "properties": {
            "id": f"urn:oid:2.49.0.1.840.0.seg.{n}",
            "event": "Winter Weather Advisory",
            "status": "Actual",
            "messageType": message_type,
            "sent": sent.isoformat(),
            "effective": sent.isoformat(),
            "expires": "2026-12-28T00:00:00+00:00",
            "ends": "2026-12-28T12:00:00+00:00",
            "severity": "Moderate",
            "certainty": "Likely",
            "urgency": "Expected",
            "headline": "Winter Weather Advisory issued December 27",
            "description": f"Segment {n}",
            "instruction": "",
            "areaDesc": "; ".join(f"Zone {z[-2:]}" for z in zones),
            "geocode": {"UGC": zones},
            "parameters": {"VTEC": [vtec], "AWIPSidentifier": ["WSWMRX"]},
            "references": [],
        },
    }


NEW = "/O.NEW.KMRX.WW.Y.0010.261227T1800Z-261228T1200Z/"


# --- the tables --------------------------------------------------------------------------


def test_event_names_are_the_nws_ones():
    path = Path(nwws.__file__).parent / "data" / "nws_hazard_colors.json"
    names = {h["event"] for h in json.loads(path.read_text())["hazards"]}
    assert set(nwws.EVENTS.values()) <= names
    assert {"WCN", "WSW", "NPW", "FFA", "FLW", "FLS", "RFW", "MWW", "CFW"} <= set(nwws.PILS)


# --- NWWS: one event over several segments -----------------------------------------------


def test_segments_of_one_event_become_one_alert(mrx, bot):  # noqa: F811
    changes = take()
    assert len(changes) == 1
    alert = Alert.objects.get()
    assert alert.event_type.name == "Winter Weather Advisory"
    assert alert.event_key == "KMRX.WW.Y.0010.2026"
    version = alert.latest_version
    assert version.affected_zones == ["TNZ012", "TNZ013", "TNZ014", "TNZ015"]
    assert alert.area_desc == "Zone 12, TN; Zone 13, TN; Zone 14, TN; Zone 15, TN"
    assert alert.geom.area == pytest.approx(4 * 0.25)
    assert "1 to 2 inches" in version.description and "2 to 4 inches" in version.description
    assert version.urgency == "Expected" and version.severity == "Moderate"
    assert alert.headline.startswith("WINTER WEATHER ADVISORY IN EFFECT")
    assert relay.relay_alert(alert.id) == Action.NEW


def test_the_api_segments_then_only_refresh_the_post(mrx, bot):  # noqa: F811
    take()
    alert = Alert.objects.get()
    relay.relay_alert(alert.id)
    later = ISSUED + timedelta(seconds=70)
    process_feature(api_segment(1, ["TNZ012", "TNZ013"], NEW), {"MRX"}, None, later)
    process_feature(api_segment(2, ["TNZ014", "TNZ015"], NEW), {"MRX"}, None, later)
    alert.refresh_from_db()
    assert alert.latest_version.source == "api"
    assert alert.geom.area == pytest.approx(4 * 0.25)  # both API segments, not just the last
    assert alert.latest_version.affected_zones == ["TNZ014", "TNZ015"]
    bot.calls.clear()
    assert relay.relay_alert(alert.id) == Action.REFRESH
    assert "post" not in bot.kinds()


# --- the API alone: segments are one alert -----------------------------------------------


def test_api_segments_combine_and_post_once(mrx, bot):  # noqa: F811
    now = ISSUED + timedelta(minutes=1)
    process_feature(api_segment(1, ["TNZ012"], NEW), {"MRX"}, None, now)
    process_feature(api_segment(2, ["TNZ013", "TNZ014"], NEW), {"MRX"}, None, now)
    alert = Alert.objects.get()
    assert alert.geom.area == pytest.approx(3 * 0.25)
    assert alert.area_desc == "Zone 12; Zone 13; Zone 14"
    assert relay.relay_alert(alert.id) == Action.NEW
    assert relay.relay_alert(alert.id) == Action.SKIP  # one post for the whole product


@pytest.mark.parametrize("cancel_first", [False, True])
def test_part_cancelled_part_continuing_stays_active(mrx, cancel_first):
    now = ISSUED + timedelta(minutes=1)
    process_feature(api_segment(1, ["TNZ012", "TNZ013"], NEW), {"MRX"}, None, now)
    sent = ISSUED + timedelta(hours=2)
    con = api_segment(2, ["TNZ013"], NEW.replace("NEW", "CON"), sent, "Update")
    can = api_segment(3, ["TNZ012"], NEW.replace("NEW", "CAN"), sent, "Cancel")
    for feature in [can, con] if cancel_first else [con, can]:
        process_feature(feature, {"MRX"}, None, sent + timedelta(minutes=1))
    alert = Alert.objects.get()
    assert alert.status == Alert.Status.ACTIVE
    assert alert.geom.area == pytest.approx(0.25)  # only the part that continues
    assert alert.area_desc == "Zone 13"


def test_every_part_cancelled_ends_it(mrx):
    now = ISSUED + timedelta(minutes=1)
    process_feature(api_segment(1, ["TNZ012", "TNZ013"], NEW), {"MRX"}, None, now)
    sent = ISSUED + timedelta(hours=2)
    for n, zone in ((2, "TNZ012"), (3, "TNZ013")):
        can = api_segment(n, [zone], NEW.replace("NEW", "CAN"), sent, "Cancel")
        process_feature(can, {"MRX"}, None, sent)
    assert Alert.objects.get().status == Alert.Status.CANCELLED


@pytest.mark.parametrize("upgrade_first", [False, True])
def test_upgrade_in_one_segment_keeps_the_watch_in_the_other(mrx, upgrade_first):
    watch = "/O.NEW.KMRX.WS.A.0003.261228T0000Z-261229T0000Z/"
    first = api_segment(1, ["TNZ012", "TNZ013"], watch)
    first["properties"]["event"] = "Winter Storm Watch"
    process_feature(first, {"MRX"}, None, ISSUED)
    sent = ISSUED + timedelta(hours=6)
    upg = api_segment(2, ["TNZ012"], watch.replace("NEW", "UPG"), sent)
    upg["properties"]["parameters"]["VTEC"].append(
        "/O.NEW.KMRX.WS.W.0004.261228T0000Z-261229T0000Z/"
    )
    upg["properties"]["event"] = "Winter Storm Warning"
    con = api_segment(3, ["TNZ013"], watch.replace("NEW", "CON"), sent, "Update")
    con["properties"]["event"] = "Winter Storm Watch"
    for feature in [upg, con] if upgrade_first else [con, upg]:
        process_feature(feature, {"MRX"}, None, sent)
    watch_alert = Alert.objects.get(event_key="KMRX.WS.A.0003.2026")
    warning = Alert.objects.get(event_key="KMRX.WS.W.0004.2026")
    assert watch_alert.status == Alert.Status.ACTIVE and watch_alert.area_desc == "Zone 13"
    assert warning.status == Alert.Status.ACTIVE and warning.area_desc == "Zone 12"


NPW = """
WWUS76 KMFR 271618
NPWMFR

Urgent - Weather Message
National Weather Service Medford OR
818 AM PST Sun Dec 27 2026

TNZ012-280030-
/O.NEW.KMFR.ZF.Y.0023.261227T1618Z-261227T1800Z/
/O.CON.KMFR.WI.Y.0031.261228T0000Z-261228T1800Z/
Zone 12-
818 AM PST Sun Dec 27 2026

...FREEZING FOG ADVISORY IN EFFECT UNTIL 10 AM PST THIS MORNING...

...WIND ADVISORY REMAINS IN EFFECT FROM 4 PM THIS AFTERNOON TO 10 AM
PST MONDAY...

* WHAT...For the Freezing Fog Advisory, visibility one quarter mile
  or less in freezing fog. For the Wind Advisory, south winds 20 to 30
  mph with gusts up to 50 mph.

$$
"""


def test_two_hazards_in_one_segment_are_two_alerts(mrx):
    meta = {**META, "awipsid": "NPWMFR", "issue": "2026-12-27T16:18:00Z", "id": "901.1"}
    Office.objects.create(code="MFR", name="Medford", states=["OR"], is_selected=True)
    changes = take(NPW, meta, now=datetime(2026, 12, 27, 16, 18, 5, tzinfo=UTC))
    assert len(changes) == 2
    fog = Alert.objects.get(event_key="KMFR.ZF.Y.0023.2026")
    wind = Alert.objects.get(event_key="KMFR.WI.Y.0031.2026")
    assert fog.event_type.name == "Freezing Fog Advisory"
    assert fog.headline.startswith("FREEZING FOG ADVISORY IN EFFECT")
    assert wind.event_type.name == "Wind Advisory"
    assert wind.headline.startswith("WIND ADVISORY REMAINS IN EFFECT")
    assert wind.latest_version.description.startswith("* WHAT...For the Freezing Fog")


# --- watches ----------------------------------------------------------------------------

WCN = """
WWUS64 KMRX 271900
WCNMRX

WATCH COUNTY NOTIFICATION FOR WATCH 612
NATIONAL WEATHER SERVICE MORRISTOWN TN
200 PM EST SUN DEC 27 2026

TNZ012-014-280100-
/O.NEW.KMRX.TO.A.0612.261227T1900Z-261228T0100Z/

THE NATIONAL WEATHER SERVICE HAS ISSUED TORNADO WATCH 612 IN EFFECT
UNTIL 8 PM EST THIS EVENING FOR THE FOLLOWING AREAS

IN TENNESSEE THIS WATCH INCLUDES 2 COUNTIES

$$
"""


def test_tornado_watch_from_the_wcn(mrx):
    meta = {**META, "awipsid": "WCNMRX", "issue": "2026-12-27T19:00:00Z", "id": "900.1"}
    (change,) = take(WCN, meta, now=datetime(2026, 12, 27, 19, 0, 4, tzinfo=UTC))
    alert = Alert.objects.get(id=change.alert_id)
    assert alert.event_type.name == "Tornado Watch"
    assert alert.event_key == "KMRX.TO.A.0612.2026"
    assert alert.geom.area == pytest.approx(2 * 0.25)  # from the zones: no polygon in a WCN
    version = alert.latest_version
    assert (version.severity, version.certainty, version.urgency) == (
        "Severe",
        "Possible",
        "Future",
    )
    assert version.ends_at == datetime(2026, 12, 28, 1, 0, tzinfo=UTC)
    assert version.description.startswith("THE NATIONAL WEATHER SERVICE HAS ISSUED")
    assert alert.headline == (
        "Tornado Watch issued 200 PM EST SUN DEC 27 2026 until 8 PM EST by NWS Morristown TN"
    )
    assert AlertVersion.objects.get().source == "nwws"
