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


@pytest.fixture(autouse=True)
def classic_cards(monkeypatch):
    """Maps here are uploaded files, as in the Classic layout (cards link theirs by URL:
    test_slack_cards)."""
    from apps.slack import cards

    monkeypatch.setattr(cards, "get", lambda: {**cards.DEFAULTS, "layout": "classic"})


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


def test_text_first_posts_before_drawing_the_map(bmx, bot):  # noqa: F811
    take()
    alert = Alert.objects.get()
    assert relay.relay_alert(alert.id, text_first=True) == Action.NEW
    assert bot.kinds() == ["post", "upload", "update"]  # text out first, map edited in
    assert [p.action for p in SlackPost.objects.filter(alert=alert)] == ["new"]


def test_text_first_is_only_for_the_first_post(bmx, bot):  # noqa: F811
    take()
    alert = Alert.objects.get()
    relay.relay_alert(alert.id)
    meta = {**META, "awipsid": "SVSBMX", "issue": "2026-12-06T15:30:00Z", "id": "1300.2"}
    take(SVS, meta, now=ISSUED + timedelta(minutes=14, seconds=5))
    bot.calls.clear()
    assert relay.relay_alert(alert.id, text_first=True) == Action.UPDATED
    # An edit keeps its map (drawn before, not after), then the thread reply.
    assert bot.kinds() == ["upload", "update", "post"]


def test_listener_posts_directly_and_falls_back_to_the_queue(bmx, monkeypatch):
    from apps.alerts import nwws_listener
    from apps.slack import tasks
    from apps.slack.delivery import DeliveryError

    NwwsConfig.objects.update_or_create(id=1, defaults={"text_first": True})
    monkeypatch.setattr(nwws_listener, "close_old_connections", lambda: None)  # test's own
    monkeypatch.setattr(nwws_listener.timezone, "now", lambda: ISSUED + timedelta(seconds=8))
    alert_ids, text_first = nwws_listener._handle(TOR, META)
    assert alert_ids == [Alert.objects.get().id] and text_first is True

    direct, queued = [], []
    monkeypatch.setattr(relay, "relay_alert", lambda i, text_first: direct.append((i, text_first)))
    monkeypatch.setattr(tasks.relay_alert, "apply_async", lambda a, countdown: queued.append(a))
    monkeypatch.setattr(tasks.relay_alert, "delay", lambda *a: queued.append(a))
    nwws_listener._post(alert_ids[0], True)
    assert direct == [(alert_ids[0], True)] and queued == []

    def rate_limited(i, text_first):
        raise DeliveryError("ratelimited", retry_after=5)

    monkeypatch.setattr(relay, "relay_alert", rate_limited)
    nwws_listener._post(alert_ids[0], True)
    assert queued == [(alert_ids[0],)]  # the worker retries it


def test_posts_say_which_feed_brought_them(bmx):
    from apps.slack import blocks

    take()  # received 8 s after issue
    alert = Alert.objects.get()
    note = blocks.source_note(alert, alert.latest_version)
    assert note == "📡 Via NWWS-OI, 8 s after issue"
    _, message = blocks.alert_message(alert, alert.latest_version, "new", source=note)
    assert note in str(message)

    feature, later = api_copy(alert.latest_version)  # 70 s after the NWWS copy
    process_feature(feature, {"BMX"}, None, later)
    alert.refresh_from_db()
    assert blocks.source_note(alert, alert.latest_version) == (
        "📡 Via NWWS-OI, 8 s after issue · "
        "full text from the NWS alerts API, 1 min 18 s after issue"
    )


def test_api_only_posts_say_so(bmx):
    from apps.slack import blocks

    product = nwws.parse_product(TOR, awips_id="TORBMX", issued=ISSUED)
    (feature,) = nwws.to_features(product, "x")
    feature["id"] = feature["properties"]["id"] = "urn:oid:2.49.0.1.840.0.abc.001.1"
    process_feature(feature, {"BMX"}, None, ISSUED + timedelta(seconds=95))
    alert = Alert.objects.get()
    assert blocks.source_note(alert, alert.latest_version) == (
        "📡 Via the NWS alerts API, 1 min 35 s after issue"
    )
    _, reply = blocks.alert_thread_reply(alert, alert.latest_version, "expired", "x")
    assert len(reply) == 1  # no source line on an expiry: that's our clock, not a message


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


# --- Config → Polling → NWWS-OI ----------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_config_page_saves_an_encrypted_login(client, admin_user, settings):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    page = client.get("/config/polling/").content.decode()
    assert 'id="nwws"' in page and "fallback" in page and "Post the text first" in page
    assert client.get("/config/nwws/")["Location"].startswith("/config/polling/")
    response = client.post("/config/nwws/", {"is_enabled": "on", "server": "nwws-oi.weather.gov"})
    assert "Enter the NWWS-OI username and password" in response.content.decode()
    client.post(
        "/config/nwws/",
        {
            "is_enabled": "on",
            "username": "jdoe@nwws-oi.weather.gov",
            "password": "s3cret",
            "server": "nwws-oi.weather.gov",
            "text_first": "on",
        },
    )
    config = NwwsConfig.get()
    assert config.is_enabled and config.username == "jdoe" and config.text_first
    assert config.password_encrypted != "s3cret" and decrypt(config.password_encrypted) == "s3cret"
    client.post("/config/nwws/", {"username": "jdoe", "server": "nwws-oi.weather.gov"})
    config.refresh_from_db()
    assert not config.is_enabled and decrypt(config.password_encrypted) == "s3cret"  # kept


# --- Level II velocity on tornado maps ------------------------------------------------------


def test_storm_motion_from_the_warning(bmx):
    from apps.alerts import radar

    take()
    version = Alert.objects.get().latest_version
    assert radar.storm_motion(version) == (236, 26)  # TIME...MOT...LOC 1530Z 236DEG 26KT
    version.raw = {"properties": {"parameters": {"eventMotionDescription": [
        "2026-12-06T15:30:00-00:00...storm...236DEG...26KT...32.95,-87.1"]}}}  # fmt: skip
    version.description = ""
    assert radar.storm_motion(version) == (236, 26)


def test_storm_relative_velocity_removes_the_storm_motion():
    import numpy as np

    from apps.alerts import level3, radar

    sweep = level3.RadialProduct(
        code=0, lat=33.0, lon=-87.0, scan_time=ISSUED, elevation=0.5, scale=2.0, offset=129.0,
        leading_flags=2, first_bin=0, gate_m=250.0,
        azimuths=np.array([359.75, 89.75, 179.75, 269.75], dtype=np.float32),
        widths=np.full(4, 0.5, dtype=np.float32),
        levels=np.full((4, 3), 149, dtype=np.uint8),  # +10 m/s everywhere
    )  # fmt: skip
    # From the south (180°) at 10 m/s: moving north, i.e. away from the radar on the
    # north radial and toward it on the south one.
    srv = radar.storm_relative(sweep, (180, round(10 * level3.KT)))
    assert abs(srv[0, 0] - 0.0) < 0.3  # north: 10 - 10 (19 kt is 9.8 m/s)
    assert abs(srv[2, 0] - 20.0) < 0.3  # south: 10 + 10
    assert abs(srv[1, 0] - 10.0) < 0.1  # east: no component


def test_tornado_map_upgrades_to_level2_after_posting(bmx, bot, monkeypatch):  # noqa: F811
    from PIL import Image

    from apps.alerts import radar

    take()
    alert = Alert.objects.get()
    assert relay.relay_alert(alert.id) == Action.NEW
    bot.calls.clear()

    monkeypatch.setattr(radar, "l2_velocity_layer", lambda version, geom, now=None: None)
    assert relay.upgrade_alert_map(alert.id) == "wait"  # no Level II yet: the task retries
    assert bot.calls == []

    drawn = []

    def layer(version, geom, now=None):
        def draw(static_map):
            drawn.append(static_map.zoom)
            return Image.new("RGBA", (static_map.width, static_map.height), (255, 0, 0, 200))

        return radar.RadarLayer("", "KBMX storm-relative velocity · Level II", "L2", render=draw)

    monkeypatch.setattr(radar, "l2_velocity_layer", layer)
    assert relay.upgrade_alert_map(alert.id) == "done"
    assert bot.kinds() == ["upload", "update"]  # map swapped in place, no reply
    assert [p.action for p in SlackPost.objects.filter(alert=alert)] == ["new"]


# --- web UI: full text and source; LSR map links ------------------------------------------


def test_alert_full_text_and_source(client, bmx):
    take()
    alert = Alert.objects.get()
    page = client.get(f"/alerts/{alert.pk}/").content.decode()
    assert "Via NWWS-OI, 8 s after issue" in page
    assert "Original NWWS-OI product text" in page and "TORNADO WARNING" in page.upper()
    assert alert.latest_version.description.split("\n")[0][:30] in page
    feature, later = api_copy(alert.latest_version)
    process_feature(feature, {"BMX"}, None, later)
    page = client.get(f"/alerts/{alert.pk}/").content.decode()
    assert "full text from the NWS alerts API" in page
    assert page.count("feed-chip") >= 3  # header + both messages
    assert "(after NWWS-OI)" in page and "Locations impacted include Centreville" in page
    assert client.get("/alerts/999999/").status_code == 404


def test_lsr_slack_post_links_to_google_maps():
    from types import SimpleNamespace

    from django.contrib.gis.geos import Point

    from apps.slack import blocks

    report = SimpleNamespace(
        event_type="HAIL", magnitude=None, magnitude_units="", location="3 N Centreville",
        county="Bibb", state="AL", office_id="BMX", remarks="", source="Trained spotter",
        event_at=ISSUED, geom=Point(-87.137, 32.99, srid=4326),
    )  # fmt: skip
    _, message = blocks.lsr_message(report)
    assert "https://www.google.com/maps/search/?api=1&query=32.99000,-87.13700" in str(message)
