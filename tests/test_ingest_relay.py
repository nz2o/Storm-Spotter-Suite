"""Ingest (real api.weather.gov fixtures, mocked HTTP) -> relay (fake Slack transports)."""

import copy
from datetime import timedelta

import httpx
import pytest
import respx
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.alerts import ingest, lsr, tasks
from apps.alerts.models import (
    Alert,
    AlertVersion,
    EventType,
    LocalStormReport,
    Office,
    TextProduct,
)
from apps.alerts.nws import NWSClient
from apps.core import status
from apps.core.crypto import encrypt
from apps.slack import maps, relay
from apps.slack.decide import Action
from apps.slack.delivery import Posted
from apps.slack.models import RelayStream, SlackConfig, SlackPost, SlackThread
from tests.conftest import load_fixture

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def classic_cards(monkeypatch):
    """Maps here are uploaded files, as in the Classic layout (cards link theirs by URL:
    test_slack_cards)."""
    from apps.slack import cards

    monkeypatch.setattr(cards, "get", lambda: {**cards.DEFAULTS, "layout": "classic"})


API = "https://api.weather.gov"
SQUARE = {
    "type": "Polygon",
    "coordinates": [[[-90, 32], [-89, 32], [-89, 33], [-90, 33], [-90, 32]]],
}


class FakeBot:
    def __init__(self):
        self.calls, self.n = [], 0

    def upload_png(self, png, title):
        self.calls.append(("upload", title))
        return "F0001"

    def upload_file(self, content, filename, title):
        self.calls.append(("upload_file", filename))
        return f"F{len(self.calls):04d}"

    def delete_file(self, file_id):
        self.calls.append(("delete_file", file_id))

    def post(self, channel, text, blocks, thread_ts=None, reply_broadcast=False):
        self.n += 1
        self.calls.append(("post", channel, text, thread_ts, reply_broadcast))
        return Posted(channel_id=channel, ts=f"1764400000.{self.n:06d}")

    def update(self, channel, ts, text, blocks):
        self.calls.append(("update", channel, ts, text))

    def delete(self, channel, ts):
        self.calls.append(("delete", channel, ts))

    def auth_test(self):
        return {"team": "Test WS", "team_id": "T1", "user": "spotterbot", "user_id": "U1"}

    def kinds(self):
        return [c[0] for c in self.calls]


class FakeWebhook:
    def __init__(self):
        self.posts, self.blocks = [], []

    def post(self, text, blocks):
        self.posts.append(text)
        self.blocks.append(blocks)


@pytest.fixture
def offices():
    # The fixture alerts come from MLB (FL), JAN (MS), MFR (OR), PSR (AZ); MFR isn't selected.
    for code, state in [("MLB", "FL"), ("JAN", "MS"), ("PSR", "AZ")]:
        Office.objects.create(code=code, name=f"NWS {code}", states=[state], is_selected=True)
    Office.objects.create(code="MFR", name="NWS MFR", states=["OR"])


@pytest.fixture
def bot(monkeypatch):
    fake = FakeBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    monkeypatch.setattr(
        maps,
        "render_alert_png",
        lambda geom, name, storm_based=False, color=None, **kwargs: b"png" if geom else None,
    )
    monkeypatch.setattr(maps, "render_point_png", lambda point, color="#FF00FF", icon=None: b"png")
    config = SlackConfig.objects.get(id=1)
    config.delivery_method = "bot"
    config.bot_token_encrypted = encrypt("xoxb-test")
    config.save()
    RelayStream.objects.filter(code__in=["alerts", "lsr"]).update(
        is_enabled=True, channel_id="C0ALERTS"
    )
    return fake


@pytest.fixture
def api():
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get(url__regex=r"/zones/\w+/\w+$").mock(
            side_effect=lambda request: httpx.Response(
                200,
                json={
                    "properties": {
                        "name": "Zone",
                        "type": "forecast",
                        "state": "MS",
                        "cwa": ["JAN"],
                    },
                    "geometry": SQUARE,
                },
            )
        )
        yield mock


def features():
    return load_fixture("nws/alerts_active_sample.json")


def serve(api, payload, etag='W/"1"'):
    api.get("/alerts/active").respond(200, json=payload, headers={"etag": etag})


def poll(now=None):
    return ingest.ingest_alerts(NWSClient(), now=now or timezone.now())


def mlb_feature(payload):
    return next(
        f for f in payload["features"] if f["properties"]["senderName"].endswith("Melbourne FL")
    )


def follow_up(feature, minutes, message_type="Update", action=None, headline=None):
    new = copy.deepcopy(feature)
    props = new["properties"]
    sent = parse_datetime(props["sent"]) + timedelta(minutes=minutes)
    props["id"] = props["id"] + f".{minutes}"
    props["sent"] = sent.isoformat()
    props["messageType"] = message_type
    if action:
        props["parameters"]["VTEC"] = [
            v.replace(".CON.", f".{action}.") for v in props["parameters"]["VTEC"]
        ]
    if headline:
        props["parameters"]["NWSheadline"] = [headline]
    return new


# --- ingest ------------------------------------------------------------------------------


def test_ingest_keeps_selected_offices_and_fills_zone_geometry(offices, api):
    serve(api, features())
    changes = poll()
    alerts = {a.office_id: a for a in Alert.objects.all()}
    assert set(alerts) == {"MLB", "JAN", "PSR"}  # MFR not selected
    assert len(changes) == 3
    assert alerts["MLB"].event_key.startswith("KMLB.FL.W.0009.")
    assert alerts["JAN"].geom is not None  # zone-based alert: union of zone shapes
    assert alerts["PSR"].event_key.startswith("urn:oid:")  # no VTEC: keyed by CAP id
    assert all(a.latest_version_id for a in alerts.values())
    feed = status.feeds()["alerts"]
    assert feed["ok"] is True
    # 4 features in the queried states, 3 from selected CWAs (MFR isn't selected).
    assert feed["detail"] == (
        "4 active in AZ,FL,MS (all offices); 3 from your CWAs (JAN,MLB,PSR); 3 changed"
    )


def test_repoll_is_idempotent_and_etag_304_skips(offices, api):
    serve(api, features())
    poll()
    assert poll() == []  # same CAP ids: nothing new
    route = api.get("/alerts/active").respond(304)
    assert poll() == []
    assert route.calls.last.request.headers["If-None-Match"] == 'W/"1"'
    assert AlertVersion.objects.count() == 3


def test_missing_user_agent_pauses_ingest_without_http(settings, offices, api):
    settings.NWS_USER_AGENT = ""
    route = api.get("/alerts/active").respond(200, json=features())
    assert tasks.ingest_alerts() == 0
    assert not route.called
    assert "NWS_USER_AGENT not set" in status.feeds()["alerts"]["detail"]


def test_downtime_rebaselines_enabled_streams(offices, api, bot):
    serve(api, features())
    now = timezone.now()
    status.set_alerts_last_ok(now - timedelta(hours=2))
    poll(now)
    assert RelayStream.objects.get(code="alerts").baseline_at == now
    assert "re-baselined" in status.events()[0]["message"]


# --- relay: bot mode ---------------------------------------------------------------------


def test_new_update_cancel_lifecycle_in_bot_mode(offices, api, bot):
    payload = features()
    serve(api, payload)
    poll()
    mlb = Alert.objects.get(office_id="MLB")

    assert relay.relay_alert(mlb.id) == Action.NEW
    assert bot.kinds() == ["upload", "post"]
    thread = SlackThread.objects.get(alert=mlb)
    assert relay.relay_alert(mlb.id) == Action.SKIP  # unchanged

    serve(
        api,
        {"features": [follow_up(mlb_feature(payload), 10, headline="Flooding continues")]},
        'W/"2"',
    )
    poll()
    bot.calls.clear()
    assert relay.relay_alert(mlb.id) == Action.UPDATED
    assert bot.kinds() == ["upload", "update", "post"]
    assert bot.calls[1][2] == thread.ts  # edited the original
    assert bot.calls[2][3] == thread.ts  # replied in its thread

    cancel = follow_up(mlb_feature(payload), 20, message_type="Cancel", action="CAN")
    serve(api, {"features": [cancel]}, 'W/"3"')
    poll()
    mlb.refresh_from_db()
    assert mlb.status == Alert.Status.CANCELLED
    bot.calls.clear()
    assert relay.relay_alert(mlb.id) == Action.CANCELLED
    assert bot.calls[-1][4] is True  # thread reply broadcast to channel
    assert relay.relay_alert(mlb.id) == Action.SKIP  # closed

    actions = list(
        SlackPost.objects.filter(alert=mlb).order_by("posted_at").values_list("action", flat=True)
    )
    assert actions == ["new", "updated", "cancelled"]


def test_baselined_alerts_are_not_posted_until_forced(offices, api, bot):
    serve(api, features())
    poll()
    RelayStream.objects.filter(code="alerts").update(baseline_at=timezone.now())
    mlb = Alert.objects.get(office_id="MLB")
    assert relay.relay_alert(mlb.id) == Action.SKIP
    results = relay.post_all_active()
    assert results[f"alert:{mlb.id}"] == Action.MANUAL
    assert SlackThread.objects.filter(alert=mlb).exists()


def test_expiry_sweep_posts_expired(offices, api, bot):
    serve(api, features())
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    relay.relay_alert(mlb.id)
    Alert.objects.filter(id=mlb.id).update(ends_at=timezone.now() - timedelta(minutes=1))
    changes = ingest.expire_alerts()
    assert [c.alert_id for c in changes if c.alert_id == mlb.id]
    assert relay.relay_alert(mlb.id, expiring=True) == Action.EXPIRED


def test_event_type_filter(offices, api, bot):
    serve(api, features())
    poll()
    stream = RelayStream.objects.get(code="alerts")
    stream.event_types.set(EventType.objects.filter(name="Tornado Warning"))
    assert relay.relay_alert(Alert.objects.get(office_id="MLB").id) == Action.SKIP


def test_missing_configuration_is_logged_not_raised(offices, api, bot):
    SlackConfig.objects.filter(id=1).update(bot_token_encrypted="")
    serve(api, features())
    poll()
    relay.relay_alert(Alert.objects.get(office_id="MLB").id)
    post = SlackPost.objects.get()
    assert not post.succeeded and "bot token" in post.error


# --- relay: webhook mode -----------------------------------------------------------------


def test_webhook_mode_posts_follow_ups(offices, api, monkeypatch):
    hook = FakeWebhook()
    monkeypatch.setattr(relay, "make_webhook", lambda url: hook)
    monkeypatch.setattr(
        maps, "render_alert_png", lambda geom, name, storm_based=False, color=None, **kwargs: b"png"
    )
    monkeypatch.setattr(maps, "publish_png", lambda png: "https://example.org/relay-maps/x.png")
    SlackConfig.objects.filter(id=1).update(delivery_method="webhook")
    RelayStream.objects.filter(code="alerts").update(
        is_enabled=True, webhook_url_encrypted=encrypt("https://hooks.slack.com/services/T/B/x")
    )
    payload = features()
    serve(api, payload)
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    relay.relay_alert(mlb.id)
    serve(api, {"features": [follow_up(mlb_feature(payload), 10, headline="New info")]}, 'W/"2"')
    poll()
    assert relay.relay_alert(mlb.id) == Action.UPDATED
    assert len(hook.posts) == 2 and hook.posts[1].startswith("UPDATED:")
    assert not SlackThread.objects.exists()


# --- LSR and HWO -------------------------------------------------------------------------


def lsr_product(text, product_id):
    office = Office.objects.get_or_create(
        code="OUN", defaults={"name": "NWS Norman", "states": ["OK"]}
    )[0]
    return TextProduct.objects.create(
        product_id=product_id,
        product_type="LSR",
        office=office,
        issued_at=timezone.now(),
        product_text=text,
        received_at=timezone.now(),
    )


def test_lsr_corrections_update_in_place_and_relay(bot):
    text = load_fixture("nws/lsr_OUN.json")["productText"]
    first = lsr.store_lsr_product(lsr_product(text, "p1"), timezone.now())
    assert len(first) == 5 and not any(c.corrected for c in first)
    assert lsr.store_lsr_product(lsr_product(text, "p2"), timezone.now()) == []  # summary repeat

    report_id = first[0].report_id
    assert relay.relay_storm_report(report_id) == Action.NEW

    corrected_text = text.replace("M61 MPH          Tillman", "M66 MPH          Tillman")
    (change,) = lsr.store_lsr_product(lsr_product(corrected_text, "p3"), timezone.now())
    report = LocalStormReport.objects.get(id=change.report_id)
    assert change.corrected and report.revision == 2 and report.corrected_at
    assert report.first_text_product.product_id == "p1"
    assert report.text_product.product_id == "p3"

    bot.calls.clear()
    assert relay.relay_storm_report(report.id, corrected=True) == Action.UPDATED
    assert bot.kinds() == ["upload", "update", "post"]


def test_hwo_relayed_when_selected_product_type(bot):
    office = Office.objects.create(
        code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True
    )
    product = TextProduct.objects.create(
        product_id="h1",
        product_type="HWO",
        office=office,
        issued_at=timezone.now(),
        product_text="HAZARDOUS WEATHER OUTLOOK ...",
        received_at=timezone.now(),
    )
    RelayStream.objects.filter(code="alerts").update(product_types=[])
    assert relay.relay_text_product(product.id) == Action.SKIP
    RelayStream.objects.filter(code="alerts").update(product_types=["HWO"])
    assert relay.relay_text_product(product.id) == Action.NEW
    assert SlackPost.objects.get(text_product=product).succeeded
    assert relay.relay_text_product(product.id) == Action.SKIP  # once only


def test_send_test_logs_a_test_post(bot):
    stream = RelayStream.objects.get(code="alerts")
    ok, detail = relay.send_test(stream)
    assert ok and SlackPost.objects.get(action="test").succeeded


def test_hwo_ingest_uses_listing_and_tolerates_none(api):
    from apps.alerts.lsr import ingest_hwo

    Office.objects.create(code="BMX", name="NWS Birmingham", states=["AL"], is_selected=True)
    Office.objects.create(code="FFC", name="NWS Peachtree City", states=["GA"], is_selected=True)
    api.get("/products/types/HWO/locations/BMX").respond(200, json={"@graph": []})
    api.get("/products/types/HWO/locations/FFC").respond(
        200,
        json={
            "@graph": [
                {"id": "old", "issuanceTime": "2026-11-28T09:00:00+00:00"},
                {"id": "new", "issuanceTime": "2026-11-29T09:00:00+00:00"},
            ]
        },
    )
    api.get("/products/new").respond(
        200,
        json={"id": "new", "issuanceTime": "2026-11-29T09:00:00+00:00", "productText": "HWO text"},
    )
    (product_id,) = ingest_hwo(NWSClient())
    assert TextProduct.objects.get(id=product_id).product_id == "new"
    feeds = status.feeds()
    assert feeds["hwo:BMX"] == {**feeds["hwo:BMX"], "ok": True, "detail": "No HWO issued recently"}
    assert ingest_hwo(NWSClient()) == []  # already stored


def test_relay_map_uses_configured_event_colour(offices, api, bot, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        maps,
        "render_alert_png",
        lambda geom, name, storm_based=False, color=None, **kwargs: (
            seen.setdefault("color", color) and b"png"
        ),
    )
    serve(api, features())
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    EventType.objects.filter(id=mlb.event_type_id).update(color_hex="#123ABC")
    relay.relay_alert(mlb.id)
    assert seen["color"] == "#123ABC"


# --- re-post as new (FR-110) -------------------------------------------------------------


def test_refire_posts_new_copy_and_updates_edit_every_copy(offices, api, bot):
    payload = features()
    serve(api, payload)
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    assert relay.relay_alert(mlb.id) == Action.NEW
    assert relay.relay_alert(mlb.id, refire=True) == Action.MANUAL  # posted before: still re-posts
    copies = list(SlackThread.objects.filter(alert=mlb).order_by("created_at"))
    assert len(copies) == 2 and copies[0].ts != copies[1].ts

    serve(api, {"features": [follow_up(mlb_feature(payload), 10, headline="More rain")]}, 'W/"2"')
    poll()
    bot.calls.clear()
    assert relay.relay_alert(mlb.id) == Action.UPDATED
    edits = [c for c in bot.calls if c[0] == "update"]
    replies = [c for c in bot.calls if c[0] == "post"]
    assert sorted(c[2] for c in edits) == sorted(t.ts for t in copies)  # every copy edited
    assert len(replies) == 1 and replies[0][3] == copies[1].ts  # reply only on the newest

    cancel = follow_up(mlb_feature(payload), 20, message_type="Cancel", action="CAN")
    serve(api, {"features": [cancel]}, 'W/"3"')
    poll()
    bot.calls.clear()
    assert relay.relay_alert(mlb.id) == Action.CANCELLED
    assert len([c for c in bot.calls if c[0] == "update"]) == 2
    reply = [c for c in bot.calls if c[0] == "post"][-1]
    assert reply[3] == copies[1].ts and reply[4] is True  # broadcast once, from the newest
    assert relay.relay_alert(mlb.id, refire=True) == Action.SKIP  # no longer active


def test_edit_failure_on_one_copy_does_not_stop_the_others(offices, api, bot, monkeypatch):
    from apps.slack.delivery import DeliveryError

    payload = features()
    serve(api, payload)
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    relay.relay_alert(mlb.id)
    relay.relay_alert(mlb.id, refire=True)
    first = SlackThread.objects.filter(alert=mlb).order_by("created_at").first()
    real_update = bot.update

    def update(channel, ts, text, blocks):
        if ts == first.ts:
            raise DeliveryError("Slack API error: message_not_found")
        real_update(channel, ts, text, blocks)

    monkeypatch.setattr(bot, "update", update)
    serve(api, {"features": [follow_up(mlb_feature(payload), 10, headline="x")]}, 'W/"2"')
    poll()
    assert relay.relay_alert(mlb.id) == Action.UPDATED
    log = SlackPost.objects.filter(alert=mlb, action="updated").get()
    assert log.succeeded and "message_not_found" in log.error


def test_refire_selected_and_all_with_summary(offices, api, bot):
    serve(api, features())
    poll()
    ids = list(Alert.objects.filter(office_id__in=["MLB", "JAN"]).values_list("id", flat=True))
    results = relay.refire_alerts(ids)
    assert len(results) == 2 and all(v == Action.MANUAL for v in results.values())
    assert "Re-post as new: 2 of 2 posted" in status.events()[0]["message"]
    assert len(relay.refire_alerts()) == 3  # all active


def test_refire_in_webhook_mode_posts_a_new_message(offices, api, monkeypatch):
    hook = FakeWebhook()
    monkeypatch.setattr(relay, "make_webhook", lambda url: hook)
    monkeypatch.setattr(maps, "render_alert_png", lambda *a, **k: None)
    SlackConfig.objects.filter(id=1).update(delivery_method="webhook")
    RelayStream.objects.filter(code="alerts").update(
        is_enabled=True, webhook_url_encrypted=encrypt("https://hooks.slack.com/services/T/B/x")
    )
    serve(api, features())
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    relay.relay_alert(mlb.id)
    assert relay.relay_alert(mlb.id, refire=True) == Action.MANUAL
    assert len(hook.posts) == 2


@pytest.mark.urls("spotter.urls_admin")
def test_status_page_refire_buttons(offices, api, bot, admin_client):
    serve(api, features())
    poll()
    page = admin_client.get("/config/status/").content.decode()
    assert "Re-post selected as new" in page and 'name="alert"' in page
    mlb = Alert.objects.get(office_id="MLB")
    response = admin_client.post("/config/alerts/refire/", {"alert": [str(mlb.id)]})
    assert b"Queued: re-posting 1 selected" in response.content
    assert SlackThread.objects.filter(alert=mlb).count() == 1  # Celery runs eagerly in tests
    assert b"Tick at least one" in admin_client.post("/config/alerts/refire/", {}).content
    admin_client.post("/config/alerts/refire/", {"all": "1"})
    assert SlackThread.objects.count() == 4  # MLB twice + JAN + PSR


def _cancelled_mlb(api):
    payload = features()
    serve(api, payload)
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    relay.relay_alert(mlb.id)
    cancel = follow_up(mlb_feature(payload), 20, message_type="Cancel", action="CAN")
    serve(api, {"features": [cancel]}, 'W/"3"')
    poll()
    relay.relay_alert(mlb.id)
    mlb.refresh_from_db()
    assert mlb.status == Alert.Status.CANCELLED
    return mlb


def test_repost_from_history_is_a_one_off_marked_not_in_effect(offices, api, bot, monkeypatch):
    mlb = _cancelled_mlb(api)
    drawn = []
    monkeypatch.setattr(
        maps, "render_alert_png", lambda geom, name, storm_based=False, color=None, **kw:
        drawn.append(kw) or b"png",
    )  # fmt: skip
    threads = SlackThread.objects.filter(alert=mlb).count()
    bot.calls.clear()
    results = relay.repost_history([mlb.id])
    assert list(results.values()) == [Action.MANUAL]
    posts = [c for c in bot.calls if c[0] == "post"]
    assert len(posts) == 1 and posts[0][3] is None  # a new message, not a thread reply
    assert posts[0][2].startswith("FROM HISTORY (not in effect): ")
    assert drawn == [{}]  # the area only: no radar, temperatures or placefiles
    assert SlackThread.objects.filter(alert=mlb).count() == threads  # nothing edits it later
    log = SlackPost.objects.filter(alert=mlb).order_by("-posted_at").first()
    assert log.action == "manual" and log.succeeded
    assert log.alert_version.message_type != "Cancel"  # the alert's text, not the cancellation
    assert "Re-post from history: 1 of 1 sent" in status.events()[0]["message"]


def test_history_repost_of_an_active_alert_is_an_ordinary_repost(offices, api, bot):
    serve(api, features())
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    assert relay.repost_from_history(mlb.id) == Action.MANUAL
    assert SlackThread.objects.filter(alert=mlb).count() == 1


@pytest.mark.urls("spotter.urls_admin")
def test_status_alert_history_search_and_repost(offices, api, bot, admin_client):
    mlb = _cancelled_mlb(api)
    assert 'id="history"' in admin_client.get("/config/status/").content.decode()
    day = timezone.localdate(mlb.first_sent_at).isoformat()
    page = admin_client.get("/config/alerts/history/", {"start": day, "end": day}).content.decode()
    assert mlb.event_key in page and "cancelled" in page
    assert "JAN" not in page  # still active: not history
    page = admin_client.get(
        "/config/alerts/history/", {"start": day, "end": day, "q": "nowhere-at-all"}
    ).content.decode()
    assert mlb.event_key not in page
    response = admin_client.post("/config/alerts/history/repost/", {"alert": [str(mlb.id)]})
    assert b"Queued: posting 1 alert(s) from the history" in response.content
    assert any(c[0] == "post" and c[2].startswith("FROM HISTORY") for c in bot.calls)
    assert b"Tick at least one" in admin_client.post("/config/alerts/history/repost/").content


def test_failed_expiry_edit_is_retried_by_the_sweep(offices, api, bot, monkeypatch):
    from datetime import timedelta

    from apps.slack.delivery import DeliveryError

    serve(api, features())
    poll()
    mlb = Alert.objects.get(office_id="MLB")
    relay.relay_alert(mlb.id)
    Alert.objects.filter(id=mlb.id).update(ends_at=timezone.now() - timedelta(minutes=1))
    ingest.expire_alerts()

    def rejected(*args, **kwargs):
        raise DeliveryError("Slack API error: invalid_blocks")

    monkeypatch.setattr(bot, "update", rejected)
    t0 = timezone.now()
    assert relay.relay_alert(mlb.id, expiring=True, now=t0) == Action.EXPIRED
    assert not SlackPost.objects.get(alert=mlb, action="expired").succeeded

    monkeypatch.undo()  # Slack accepts again
    monkeypatch.setattr(relay, "make_bot", lambda token: bot)
    monkeypatch.setattr(maps, "render_alert_png", lambda *a, **k: b"png")
    assert relay.retry_failed_closings(now=t0 + timedelta(minutes=2)) == {}  # backoff
    assert relay.retry_failed_closings(now=t0 + timedelta(minutes=11)) == {mlb.id: Action.EXPIRED}
    assert SlackPost.objects.filter(alert=mlb, action="expired", succeeded=True).exists()
    assert relay.retry_failed_closings(now=t0 + timedelta(minutes=30)) == {}  # done


# --- FR-151 split by CWA -------------------------------------------------------------------


def split_alerts(**channels):
    from apps.slack.models import RelayStreamOffice

    stream = RelayStream.objects.get(code="alerts")
    stream.split_by_cwa = True
    stream.save()
    for code, channel in channels.items():
        RelayStreamOffice.objects.create(stream=stream, office_id=code, channel_id=channel)
    return stream


def test_split_by_cwa_routes_each_office_to_its_channel(offices, api, bot):
    split_alerts(MLB="C0MLB")
    serve(api, features())
    poll()
    mlb, jan = Alert.objects.get(office_id="MLB"), Alert.objects.get(office_id="JAN")
    relay.relay_alert(mlb.id)
    relay.relay_alert(jan.id)
    posts = [c[1] for c in bot.calls if c[0] == "post"]
    assert posts == ["C0MLB", "C0ALERTS"]  # JAN has no own channel: the stream's
    assert SlackThread.objects.get(alert=mlb).channel_id == "C0MLB"


def test_split_off_keeps_one_channel(offices, api, bot):
    stream = split_alerts(MLB="C0MLB")
    stream.split_by_cwa = False
    stream.save()
    serve(api, features())
    poll()
    relay.relay_alert(Alert.objects.get(office_id="MLB").id)
    assert [c[1] for c in bot.calls if c[0] == "post"] == ["C0ALERTS"]


def test_split_text_products_and_lsrs_by_office(bot):
    from apps.slack.models import RelayStreamOffice

    office = Office.objects.create(code="OUN", name="NWS Norman", is_selected=True)
    lsr_stream = RelayStream.objects.get(code="lsr")
    lsr_stream.split_by_cwa = True
    lsr_stream.save()
    RelayStreamOffice.objects.create(stream=lsr_stream, office=office, channel_id="C0OUNLSR")
    text = load_fixture("nws/lsr_OUN.json")["productText"]
    first = lsr.store_lsr_product(lsr_product(text, "p1"), timezone.now())
    relay.relay_storm_report(first[0].report_id)
    split_alerts(OUN="C0OUN")
    RelayStream.objects.filter(code="alerts").update(product_types=["HWO"])
    product = TextProduct.objects.create(
        product_id="h1", product_type="HWO", office=office, issued_at=timezone.now(),
        product_text="HAZARDOUS WEATHER OUTLOOK ...", received_at=timezone.now(),
    )  # fmt: skip
    relay.relay_text_product(product.id)
    assert [c[1] for c in bot.calls if c[0] == "post"] == ["C0OUNLSR", "C0OUN"]


def test_split_webhooks_by_office(offices, api, monkeypatch):
    from apps.slack.models import RelayStreamOffice

    hooks = {}
    monkeypatch.setattr(relay, "make_webhook", lambda url: hooks.setdefault(url, FakeWebhook()))
    monkeypatch.setattr(maps, "render_alert_png", lambda *a, **k: None)
    SlackConfig.objects.filter(id=1).update(delivery_method="webhook")
    stream = RelayStream.objects.get(code="alerts")
    stream.is_enabled, stream.split_by_cwa = True, True
    stream.webhook_url_encrypted = encrypt("https://hooks.slack.com/all")
    stream.save()
    RelayStreamOffice.objects.create(
        stream=stream, office_id="MLB", webhook_url_encrypted=encrypt("https://hooks.slack.com/mlb")
    )
    serve(api, features())
    poll()
    relay.relay_alert(Alert.objects.get(office_id="MLB").id)
    relay.relay_alert(Alert.objects.get(office_id="JAN").id)
    assert len(hooks["https://hooks.slack.com/mlb"].posts) == 1
    assert len(hooks["https://hooks.slack.com/all"].posts) == 1
