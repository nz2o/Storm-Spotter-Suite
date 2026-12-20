"""Config → Test messages, and FTM/PNS text-product ingest."""

import io
from datetime import timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Point
from django.utils import timezone
from PIL import Image

from apps.alerts import lsr
from apps.alerts.models import Alert, EventType, LocalStormReport, Office, SpcProduct, TextProduct
from apps.alerts.nws import NWSClient
from apps.core.crypto import encrypt
from apps.slack import maps, relay, testing
from apps.slack.delivery import Posted
from apps.slack.models import RelayStream, SlackConfig, SlackPost
from tests.conftest import load_fixture

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def classic_cards(monkeypatch):
    """Maps here are uploaded files, as in the Classic layout (cards link theirs by URL:
    test_slack_cards)."""
    from apps.slack import cards

    monkeypatch.setattr(cards, "get", lambda: {**cards.DEFAULTS, "layout": "classic"})


API = "https://api.weather.gov"


def tiny_png(color=(120, 160, 200)):
    buffer = io.BytesIO()
    Image.new("RGB", (maps.WIDTH, maps.HEIGHT), color).save(buffer, format="PNG")
    return buffer.getvalue()


class RecordingBot:
    def __init__(self):
        self.posts, self.uploads = [], []

    def upload_png(self, png, title):
        self.uploads.append(png)
        return "F-TEST"

    def post(self, channel, text, blocks, thread_ts=None, reply_broadcast=False):
        self.posts.append({"channel": channel, "text": text, "blocks": blocks})
        return Posted(channel_id=channel, ts=f"1.{len(self.posts):06d}")

    def update(self, *args, **kwargs):
        raise AssertionError("tests never edit")


@pytest.fixture
def setup(monkeypatch):
    office = Office.objects.create(
        code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True, is_primary=True,
        boundary=MultiPolygon(Point(-86.8, 33.4, srid=4326).buffer(0.8), srid=4326),
    )  # fmt: skip
    bot = RecordingBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: bot)
    seen = {}

    def render_alert(geom, name, storm_based=False, color=None, **kwargs):
        seen.update(geom=geom, storm_based=storm_based, name=name)
        return tiny_png()

    monkeypatch.setattr(maps, "render_alert_png", render_alert)
    monkeypatch.setattr(
        maps, "render_point_png", lambda point, color="#FF00FF", icon=None: tiny_png()
    )
    monkeypatch.setattr(maps, "render_outlook_png", lambda product, boundaries: tiny_png())
    SlackConfig.objects.filter(id=1).update(
        delivery_method="bot", bot_token_encrypted=encrypt("xoxb-t")
    )
    for code, channel in [
        ("alerts", "C0ALERTS"),
        ("lsr", "C0LSR"),
        ("spotter", "C0SPOT"),
        ("spc", "C0SPC"),
    ]:
        RelayStream.objects.filter(code=code).update(channel_id=channel)
    return SimpleSetup(office, bot, seen)


class SimpleSetup:
    def __init__(self, office, bot, seen):
        self.office, self.bot, self.seen = office, bot, seen


def assert_marked(post):
    blocks = post["blocks"]
    assert blocks[0]["type"] == "header" and blocks[0]["text"]["text"] == "🧪 TEST MESSAGE ONLY 🧪"
    assert blocks[-1]["text"]["text"].startswith("*TEST MESSAGE ONLY — this is not a real")
    assert post["text"].startswith("TEST MESSAGE ONLY — ")


def send(category, **options):
    return testing.send_test_message(category, options, sent_by="admin")


def test_alert_test_is_marked_logged_and_stores_nothing(setup):
    tornado = EventType.objects.get(name="Tornado Warning")
    ok, detail = send("alert", event_type=tornado.id, variant="new")
    assert ok, detail
    (post,) = setup.bot.posts
    assert_marked(post)
    assert post["channel"] == "C0ALERTS"
    assert "Tornado Warning" in post["text"]
    assert setup.seen["storm_based"] is True  # small polygon, not the whole CWA
    assert setup.seen["geom"].area < setup.office.boundary.area
    log = SlackPost.objects.get()
    assert log.action == "test" and log.succeeded and log.alert_id is None
    assert not Alert.objects.exists()


def test_zone_based_alert_uses_the_cwa_area(setup):
    advisory = EventType.objects.get(name="Wind Advisory")
    send("alert", event_type=advisory.id)
    assert setup.seen["storm_based"] is False
    assert setup.seen["geom"].equals(setup.office.boundary)


@pytest.mark.parametrize(
    ("variant", "banner"),
    [("updated", "UPDATED"), ("cancelled", "CANCELLED"), ("expired", "EXPIRED")],
)
def test_variants_show_their_banner(setup, variant, banner):
    send(
        "alert",
        event_type=EventType.objects.get(name="Severe Thunderstorm Warning").id,
        variant=variant,
    )
    texts = " ".join(
        b.get("text", {}).get("text", "") for b in setup.bot.posts[0]["blocks"] if b.get("text")
    )
    assert banner in texts


def test_map_image_is_stamped_red(setup):
    send("alert", event_type=EventType.objects.get(name="Tornado Warning").id)
    stamped = Image.open(io.BytesIO(setup.bot.uploads[0])).convert("RGB")
    r, g, b = stamped.getpixel((10, 10))  # banner across the top
    assert r > 150 and g < 60 and b < 60


def test_lsr_spotter_and_text_tests(setup):
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get(url__regex=r"/products/types/FTM/locations/BMX$").respond(200, json={"@graph": []})
        assert send("lsr", corrected=True)[0]
        assert send("spotter")[0]
        assert send("text", product_type="FTM")[0]
    lsr_post, spotter_post, ftm_post = setup.bot.posts
    for post in (lsr_post, spotter_post, ftm_post):
        assert_marked(post)
    assert lsr_post["channel"] == "C0LSR" and "CORRECTED" in lsr_post["text"]
    assert spotter_post["channel"] == "C0SPOT" and "Spotter report:" in spotter_post["text"]
    assert "Radar status message" in ftm_post["text"]
    assert "KBMX RADAR IS DOWN" in str(ftm_post["blocks"])  # canned sample when none exists
    assert not LocalStormReport.objects.exists() and not TextProduct.objects.exists()


def test_spc_test_uses_latest_product_or_explains(setup):
    ok, detail = send("spc", spc_kind="D1")
    assert not ok and "No Day 1 Convective Outlook has been fetched yet" in detail
    SpcProduct.objects.create(
        kind="D1", series_key="D1-x", issued_at=timezone.now(), valid_from=timezone.now(),
        valid_to=timezone.now() + timedelta(hours=8), overlap_offices=["BMX"], max_category="SLGT",
        details={"categories": {"BMX": "SLGT"}}, source_url="https://www.spc.noaa.gov/x",
        received_at=timezone.now(),
    )  # fmt: skip
    ok, detail = send("spc", spc_kind="D1")
    assert ok, detail
    assert setup.bot.posts[0]["channel"] == "C0SPC" and "Slight Risk" in setup.bot.posts[0]["text"]


def test_stream_override_and_errors(setup):
    tornado = EventType.objects.get(name="Tornado Warning")
    ok, _ = testing.send_test_message(
        "alert", {"event_type": tornado.id}, "admin", stream_code="spc"
    )
    assert ok and setup.bot.posts[0]["channel"] == "C0SPC"
    RelayStream.objects.filter(code="lsr").update(channel_id="")
    ok, detail = send("lsr")
    assert not ok and "channel" in detail
    Office.objects.update(is_selected=False, is_primary=False)
    ok, detail = send("spotter")
    assert not ok and "Select a CWA first" in detail


def test_stamp_test_handles_empty():
    assert maps.stamp_test(None) is None


@pytest.mark.urls("spotter.urls_admin")
def test_console_page_and_send(setup, admin_client):
    page = admin_client.get("/config/streams/").content.decode()
    assert "TEST MESSAGE ONLY" in page and "Tornado Warning" in page
    tornado = EventType.objects.get(name="Tornado Warning")
    response = admin_client.post(
        "/config/test-messages/send/",
        {"category": "alert", "event_type": tornado.id, "variant": "new"},
    )
    assert b"Test Tornado Warning sent to the NWS watches" in response.content
    bad = admin_client.post("/config/test-messages/send/", {"category": "alert"})
    assert b"Choose an event type" in bad.content


# --- FTM / PNS ingest --------------------------------------------------------------------


def listing(*hours_ago):
    now = timezone.now()
    return {
        "@graph": [
            {"id": f"p{h}", "issuanceTime": (now - timedelta(hours=h)).isoformat()}
            for h in hours_ago
        ]
    }


def test_ftm_pns_take_every_recent_product_oldest_first(setup):
    ftm = load_fixture("nws/ftm_sample.json")
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get("/products/types/FTM/locations/BMX").respond(200, json=listing(1, 5, 30))
        mock.get("/products/types/HWO/locations/BMX").respond(200, json=listing(2, 20))
        mock.get(url__regex=r"/products/p\d+$").mock(
            side_effect=lambda request: __import__("httpx").Response(
                200, json={**ftm, "id": request.url.path.rsplit("/", 1)[-1]}
            )
        )
        ids = lsr.ingest_text_products(NWSClient(), ["FTM", "HWO"])
    stored = list(TextProduct.objects.filter(id__in=ids).values_list("product_type", "product_id"))
    assert ("FTM", "p5") in stored and ("FTM", "p1") in stored
    assert ("FTM", "p30") not in stored  # older than 24 h
    assert [pid for t, pid in stored if t == "HWO"] == ["p2"]  # HWO: newest only
    ftm_ids = [
        pid
        for t, pid in TextProduct.objects.filter(product_type="FTM")
        .order_by("id")
        .values_list("product_type", "product_id")
    ]
    assert ftm_ids == ["p5", "p1"]  # oldest first


def test_ftm_relayed_only_when_ticked(setup):
    product = TextProduct.objects.create(
        product_id="f1", product_type="FTM", office=setup.office, issued_at=timezone.now(),
        product_text="KBMX RADAR IS DOWN", received_at=timezone.now(),
    )  # fmt: skip
    RelayStream.objects.filter(code="alerts").update(is_enabled=True, product_types=["HWO"])
    assert relay.relay_text_product(product.id) == "skip"
    RelayStream.objects.filter(code="alerts").update(product_types=["HWO", "FTM"])
    assert relay.relay_text_product(product.id) == "new"
    assert "Radar status message" in setup.bot.posts[0]["text"]


def _report_link(post):
    for block in post["blocks"]:
        for element in block.get("elements", []):
            text = element.get("text", "")
            if isinstance(text, dict) and "Report" in text.get("text", ""):
                return f"{element['url']}|"  # the card's button
            if isinstance(text, str) and "Report what you see" in text:
                return text
    return None


def test_alert_test_links_to_a_test_report(setup, settings):
    settings.PUBLIC_BASE_URL = "https://spotter.example"
    tornado = EventType.objects.get(name="Tornado Warning")
    assert send("alert", event_type=tornado.id, variant="new")[0]
    link = _report_link(setup.bot.posts[-1])
    assert link and f"https://spotter.example/report/?test={tornado.id}|" in link

    assert send("alert", event_type=tornado.id, variant="expired")[0]
    assert _report_link(setup.bot.posts[-1]) is None  # no link on a closing post

    RelayStream.objects.filter(code="alerts").update(include_report_link=False)
    assert send("alert", event_type=tornado.id, variant="new")[0]
    assert _report_link(setup.bot.posts[-1]) is None
