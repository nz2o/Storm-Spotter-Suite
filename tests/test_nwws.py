"""NWWS-OI: warnings from the text product, the API as fallback, one Slack post per message
(owner request 2026-12-06)."""

import copy
from datetime import UTC, datetime, timedelta

import pytest

from apps.alerts import nwws
from apps.alerts.ingest import process_feature
from apps.alerts.models import Alert, AlertVersion, NwwsConfig, Office, Zone
from apps.core.crypto import decrypt
from apps.slack import relay
from apps.slack.decide import Action, AlertRelayContext, decide
from apps.slack.models import SlackPost
from tests.test_ingest_relay import bot  # noqa: F401

pytestmark = pytest.mark.django_db

ISSUED = datetime(2026, 12, 6, 15, 16, tzinfo=UTC)
META = {"awipsid": "TORBMX", "issue": "2026-12-06T15:16:00Z", "id": "1234.5", "cccc": "KBMX"}

TOR = """
WFUS54 KBMX 061516
TORBMX
ALC007-125-061545-
/O.NEW.KBMX.TO.W.0012.261206T1516Z-261206T1545Z/

BULLETIN - EAS ACTIVATION REQUESTED
Tornado Warning
National Weather Service Birmingham AL
916 AM CST Sun Dec 6 2026

The National Weather Service in Birmingham has issued a

* Tornado Warning for...
  Central Bibb County in central Alabama...
  Southeastern Tuscaloosa County in west central Alabama...

* Until 945 AM CST.

* At 916 AM CST, a severe thunderstorm capable of producing a tornado
  was located near Centreville, moving northeast at 30 mph.

  HAZARD...Tornado.

  SOURCE...Radar indicated rotation.

PRECAUTIONARY/PREPAREDNESS ACTIONS...

TAKE COVER NOW! Move to a basement or an interior room on the lowest
floor of a sturdy building.

&&

LAT...LON 3305 8722 3299 8701 3285 8702 3285
      8723
TIME...MOT...LOC 1516Z 236DEG 26KT 3292 8714

TORNADO...RADAR INDICATED
MAX HAIL SIZE...<.75 IN

$$

Smith
"""

SVS = """
WWUS54 KBMX 061530
SVSBMX

Severe Weather Statement
National Weather Service Birmingham AL
930 AM CST Sun Dec 6 2026

ALC125-061545-
/O.CAN.KBMX.TO.W.0012.000000T0000Z-261206T1545Z/
Tuscaloosa AL-
930 AM CST Sun Dec 6 2026

...THE TORNADO WARNING FOR SOUTHEASTERN TUSCALOOSA COUNTY IS CANCELLED...

The storm has moved out of the warned area.

LAT...LON 3305 8722 3299 8701 3285 8702 3285 8723

$$

ALC007-061545-
/O.CON.KBMX.TO.W.0012.000000T0000Z-261206T1545Z/
Bibb AL-
930 AM CST Sun Dec 6 2026

...A TORNADO WARNING REMAINS IN EFFECT UNTIL 945 AM CST FOR
CENTRAL BIBB COUNTY...

At 930 AM CST, a severe thunderstorm capable of producing a tornado
was located over Brent, moving northeast at 30 mph.

&&

LAT...LON 3300 8715 3295 8705 3288 8706 3288 8716
TIME...MOT...LOC 1530Z 236DEG 26KT 3295 8710

TORNADO...RADAR INDICATED
TORNADO DAMAGE THREAT...CONSIDERABLE

$$
"""


@pytest.fixture
def bmx():
    office = Office.objects.create(code="BMX", name="Birmingham", states=["AL"], is_selected=True)
    Zone.objects.create(ugc="ALC007", name="Bibb", zone_type="county", state="AL", cwa="BMX")
    Zone.objects.create(ugc="ALC125", name="Tuscaloosa", zone_type="county", state="AL", cwa="BMX")
    return office


def take(text=TOR, meta=META, now=None):
    return nwws.ingest_product(text, meta, client=None, now=now or ISSUED + timedelta(seconds=8))


def api_copy(version, delay=timedelta(seconds=70)):
    """The api.weather.gov feature for the same message (fuller CAP text, a minute later)."""
    feature = copy.deepcopy(version.raw)
    props = feature["properties"]
    props["id"] = "urn:oid:2.49.0.1.840.0.abc.001.1"
    props["description"] = props["description"] + "\n\nLocations impacted include Centreville."
    props["headline"] = "Tornado Warning issued December 6 at 9:16AM CST until 9:45AM CST"
    props["parameters"]["NWSheadline"] = []
    props.pop("nwwsText", None)
    feature["id"] = props["id"]
    return feature, version.received_at + delay


# --- parsing -----------------------------------------------------------------------------


def test_parses_a_tornado_warning():
    product = nwws.parse_product(TOR, awips_id="TORBMX", issued=ISSUED)
    assert product.office_name == "Birmingham AL" and product.wmo == "WFUS54 KBMX 061516"
    (seg,) = product.segments
    assert seg.zones == ["ALC007", "ALC125"]
    assert seg.vtec == ["/O.NEW.KBMX.TO.W.0012.261206T1516Z-261206T1545Z/"]
    ring = seg.polygon["coordinates"][0]
    assert ring[0] == [-87.22, 33.05] and ring[-1] == ring[0] and len(ring) == 5
    assert seg.description.startswith("The National Weather Service in Birmingham")
    assert "PRECAUTIONARY" not in seg.description
    assert seg.instruction.startswith("TAKE COVER NOW!")
    assert seg.params == {"tornadoDetection": ["RADAR INDICATED"], "maxHailSize": ["<.75 IN"]}


def test_double_spaced_wire_text_is_normalized():
    doubled = "\n\n".join(TOR.strip().split("\n"))
    product = nwws.parse_product(doubled, awips_id="TORBMX", issued=ISSUED)
    (seg,) = product.segments
    assert seg.zones == ["ALC007", "ALC125"] and seg.polygon is not None
    assert seg.instruction.startswith("TAKE COVER NOW!")


def test_ugc_ranges_and_states():
    codes, expiry = nwws.parse_ugc("ALC007-073>075-MSZ001-002-061545-")
    assert codes == ["ALC007", "ALC073", "ALC074", "ALC075", "MSZ001", "MSZ002"]
    assert expiry == "061545"


def test_features_look_like_the_api(bmx):
    product = nwws.parse_product(TOR, awips_id="TORBMX", issued=ISSUED)
    (feature,) = nwws.to_features(product, "1234.5")
    props = feature["properties"]
    assert props["event"] == "Tornado Warning" and props["messageType"] == "Alert"
    assert props["areaDesc"] == "Bibb, AL; Tuscaloosa, AL"
    assert props["ends"].startswith("2026-12-06T15:45")
    assert props["parameters"]["NWSheadline"] == [
        "Tornado Warning issued 916 AM CST Sun Dec 6 2026 until 945 AM CST by NWS Birmingham AL"
    ]


# --- ingest and relay --------------------------------------------------------------------


def test_nwws_posts_then_the_api_copy_only_edits(bmx, bot):  # noqa: F811
    changes = take()
    assert len(changes) == 1
    alert = Alert.objects.get()
    assert alert.event_key == "KBMX.TO.W.0012.2026" and alert.geom is not None
    assert alert.latest_version.source == "nwws"
    assert relay.relay_alert(alert.id) == Action.NEW
    assert bot.kinds().count("post") == 1

    feature, later = api_copy(alert.latest_version)
    changes = process_feature(feature, {"BMX"}, None, later)
    assert len(changes) == 1
    alert.refresh_from_db()
    assert alert.latest_version.source == "api"  # fuller text is now current
    bot.calls.clear()
    assert relay.relay_alert(alert.id) == Action.REFRESH
    assert bot.kinds() == ["upload", "update"]  # edited in place: no new post, no reply
    log = SlackPost.objects.filter(alert=alert).order_by("posted_at")
    assert [p.action for p in log] == ["new", "updated"]
    bot.calls.clear()
    assert relay.relay_alert(alert.id) == Action.SKIP  # nothing more to do


def test_api_first_then_nwws_is_ignored(bmx, bot):  # noqa: F811
    product = nwws.parse_product(TOR, awips_id="TORBMX", issued=ISSUED)
    (feature,) = nwws.to_features(product, "x")
    feature["id"] = feature["properties"]["id"] = "urn:oid:2.49.0.1.840.0.abc.001.1"
    process_feature(feature, {"BMX"}, None, ISSUED + timedelta(seconds=40))
    assert take(now=ISSUED + timedelta(seconds=55)) == []
    assert AlertVersion.objects.count() == 1 and AlertVersion.objects.get().source == "api"


def test_statement_continuing_part_is_the_current_state(bmx, bot):  # noqa: F811
    take()
    alert = Alert.objects.get()
    relay.relay_alert(alert.id)
    meta = {**META, "awipsid": "SVSBMX", "issue": "2026-12-06T15:30:00Z", "id": "1300.2"}
    changes = take(SVS, meta, now=ISSUED + timedelta(minutes=14, seconds=5))
    assert len(changes) == 1
    alert.refresh_from_db()
    assert alert.status == Alert.Status.ACTIVE  # the CAN part was only Tuscaloosa County
    assert alert.headline.startswith("A TORNADO WARNING REMAINS IN EFFECT")
    assert alert.area_desc == "Bibb, AL"
    assert alert.latest_version.raw["properties"]["parameters"]["tornadoDamageThreat"] == [
        "CONSIDERABLE"
    ]
    bot.calls.clear()
    assert relay.relay_alert(alert.id) == Action.UPDATED  # a real update: edit + reply
    assert "post" in bot.kinds()


def test_api_copy_of_an_older_statement_doesnt_replace_the_newer_one(bmx, bot):  # noqa: F811
    take()
    first = {**META, "awipsid": "SVSBMX", "issue": "2026-12-06T15:30:00Z", "id": "1300.2"}
    take(SVS, first, now=ISSUED + timedelta(minutes=14, seconds=5))
    second = {**first, "issue": "2026-12-06T15:33:00Z", "id": "1300.3"}
    take(SVS.replace("over Brent", "near Brent"), second, now=ISSUED + timedelta(minutes=17))
    alert = Alert.objects.get()
    newest = alert.latest_version
    assert newest.sent_at == datetime(2026, 12, 6, 15, 33, tzinfo=UTC)
    older = AlertVersion.objects.get(cap_id="nwws:1300.2:1")
    feature, later = api_copy(older)
    process_feature(feature, {"BMX"}, None, later)
    alert.refresh_from_db()
    assert alert.latest_version_id == newest.id  # its twin is the 15:30 one, not current


def test_offices_not_selected_and_other_products_are_skipped(bmx):
    assert take(TOR.replace("KBMX", "KHUN"), {**META, "awipsid": "TORHUN"}) == []
    assert take(TOR, {**META, "awipsid": "AFDBMX"}) == []
    assert not Alert.objects.exists()


def test_test_products_are_ignored(bmx):
    assert take(TOR.replace("/O.NEW", "/T.NEW")) == []


def test_webhook_mode_doesnt_repost_the_api_copy(bmx, bot, monkeypatch):  # noqa: F811
    take()
    alert = Alert.objects.get()
    relay.relay_alert(alert.id)
    from apps.slack.models import SlackConfig

    SlackConfig.objects.filter(id=1).update(delivery_method="webhook")
    feature, later = api_copy(alert.latest_version)
    process_feature(feature, {"BMX"}, None, later)
    assert relay.relay_alert(alert.id) == Action.SKIP


def test_decide_refresh_only_for_a_posted_twin():
    base = dict(
        stream_enabled=True,
        event_type_allowed=True,
        baseline_at=None,
        alert_status="active",
        version_sent_at=ISSUED,
        content_sha256="b",
        posted_before=True,
        last_posted_action="new",
        last_posted_sha256="a",
    )
    assert decide(AlertRelayContext(**base, twin_posted=True)) == Action.REFRESH
    assert decide(AlertRelayContext(**base)) == Action.UPDATED
    closed = {**base, "alert_status": "cancelled"}
    assert decide(AlertRelayContext(**closed, twin_posted=True)) == Action.CANCELLED


# --- Config → NWWS-OI --------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_config_page_saves_an_encrypted_login(client, admin_user, settings):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    page = client.get("/config/nwws/").content.decode()
    assert "NWWS-OI login" in page and "fallback" in page
    response = client.post("/config/nwws/", {"is_enabled": "on", "server": "nwws-oi.weather.gov"})
    assert "Enter the NWWS-OI username and password" in response.content.decode()
    client.post(
        "/config/nwws/",
        {
            "is_enabled": "on",
            "username": "jdoe@nwws-oi.weather.gov",
            "password": "s3cret",
            "server": "nwws-oi.weather.gov",
        },
    )
    config = NwwsConfig.get()
    assert config.is_enabled and config.username == "jdoe"
    assert config.password_encrypted != "s3cret" and decrypt(config.password_encrypted) == "s3cret"
    client.post("/config/nwws/", {"username": "jdoe", "server": "nwws-oi.weather.gov"})
    config.refresh_from_db()
    assert not config.is_enabled and decrypt(config.password_encrypted) == "s3cret"  # kept
