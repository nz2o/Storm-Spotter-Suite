"""Slack alert cards (owner request 2026-12-19): the coloured card layout, Classic, small
maps, @-mentions of members inside and @here, and how a card is sent."""

import pytest
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.slack import blocks, cards
from apps.slack.decide import Action
from apps.whereabouts import config, inside, resolve

from .test_live_map import make_alert

pytestmark = pytest.mark.django_db
IN = Point(-86.5, 33.5, srid=4326)
IMAGE = {"slack_file_id": "F123"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch, settings):
    settings.PUBLIC_BASE_URL = "https://sss.example"
    cache.clear()
    monkeypatch.setattr(resolve, "_aprs", lambda minutes: [])
    yield
    cache.clear()


def tornado(**params):
    alert = make_alert("Tornado Warning", "KBMX.TO.W.0042.2026")
    version = alert.latest_version
    version.raw["properties"]["parameters"] = {
        "tornadoDetection": ["RADAR INDICATED"], "maxHailSize": ["1.75"],
        "maxWindGust": ["70 MPH"], "tornadoDamageThreat": ["CONSIDERABLE"],
        "eventMotionDescription": ["2026-12-19T01:34:00-00:00...storm...235DEG...30KT..."],
        **params,
    }  # fmt: skip
    version.save()
    return alert


def by_type(blocks_, kind):
    return [b for b in blocks_ if b.get("type") == kind]


def test_card_layout():
    alert = tornado()
    text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, IMAGE,
                                     report_url="https://sss.example/report/?alert=1")  # fmt: skip
    marker = out[0]
    assert marker["type"] == cards.COLOR_BLOCK and marker["color"] == "#" + (
        alert.event_type.color_hex.lstrip("#").upper()
    )
    assert by_type(out, "header")[0]["text"]["text"].endswith("Tornado Warning")
    summary = by_type(out, "section")[0]["text"]["text"]
    where, times, hazards = summary.split("\n")
    assert where.startswith("Jefferson, AL") and times.startswith("*Until* ")
    assert "· *Issued* " in times
    for want in ("*Tornado:* Radar indicated", "1.75 in", "70 mph", "Considerable",
                 "NE at 35 mph"):  # fmt: skip
        assert want in hazards
    kinds = [b["type"] for b in out]
    # Above Slack's "Show more": title, map, summary, buttons.
    assert kinds[1:5] == ["header", "image", "section", "actions"]
    assert by_type(out, "image")[0]["slack_file"]["id"] == "F123"
    buttons = by_type(out, "actions")[0]["elements"]
    assert [b["action_id"] for b in buttons] == ["open_map", "inside", "report", "nws_text"]
    assert buttons[0]["url"] == f"https://sss.example/?alert={alert.pk}"
    assert buttons[0]["style"] == "danger" and buttons[1]["url"].endswith("&detail=1")
    assert "Tornado Warning" in text


def test_ended_card_is_grey_with_no_map_buttons():
    alert = tornado()
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.EXPIRED, IMAGE)
    assert out[0]["color"] == "#9CA3AF"
    ids = [b["action_id"] for a in by_type(out, "actions") for b in a["elements"]]
    assert "open_map" not in ids and "inside" not in ids


def test_classic_layout_and_thumbnails():
    cards.save({"layout": "classic"})
    alert = tornado()
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, IMAGE)
    assert not any(b["type"] == cards.COLOR_BLOCK for b in out)
    assert by_type(out, "image") and not by_type(out, "header")
    cards.save({"layout": "card", "small_maps": "thumbnail"})
    advisory = make_alert("Wind Advisory", "KBMX.WI.Y.0001.2026", storm_based=False)
    _text, out = blocks.alert_message(advisory, advisory.latest_version, Action.NEW, IMAGE)
    assert not by_type(out, "image")
    assert by_type(out, "section")[0]["accessory"]["slack_file"]["id"] == "F123"
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, IMAGE)
    assert by_type(out, "image")  # warnings keep the large map
    cards.save({"layout": "classic"})
    _text, out = blocks.alert_message(advisory, advisory.latest_version, Action.NEW, IMAGE)
    assert not by_type(out, "image") and out[0]["accessory"]["type"] == "image"


def test_here_and_mentions(django_user_model):
    cards.save({"here_types": ["Tornado Warning"], "mention_inside": True})
    config.save(enabled=True, audience="signed_in")
    alice = django_user_model.objects.create_user(
        "alice", password="x", first_name="Alice", slack_user_id="UALICE",
        slack_mention_inside=True,
    )  # fmt: skip
    bob = django_user_model.objects.create_user("bob", password="x", first_name="Bob",
                                                slack_user_id="UBOB")  # fmt: skip
    from apps.accounts.models import UserPresence

    for user in (alice, bob):
        UserPresence.objects.create(user=user, location=IN, located_at=timezone.now(),
                                    status="mobile", tracking=True)  # fmt: skip
    alert = tornado()
    mentions = inside.slack_mentions(alert)
    assert mentions == {alice.pk: "UALICE"}  # Bob didn't ask
    config.save(alert_slack=True)
    cache.clear()
    listed = inside.slack_text(alert, mentions=mentions)
    assert "<@UALICE>" in listed and "Bob" in listed and "<@UBOB>" not in listed
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW,
                                      inside=listed, mentions=["UALICE"])  # fmt: skip
    lead = out[0]["lead"]
    assert lead.startswith("<!here>") and "<@UALICE>" in lead
    message = cards.to_message("fallback", out)
    assert message["text"] == lead and message["attachments"][0]["fallback"] == "fallback"
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.CANCELLED,
                                      mentions=["UALICE"])  # fmt: skip
    assert out[0]["lead"] == ""  # nothing to shout about once it's over
    cards.save({"layout": "classic"})
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW,
                                      mentions=["UALICE"])  # fmt: skip
    assert out[0]["text"]["text"].startswith("<!here>")  # in the blocks, so it notifies


def test_cards_are_sent_as_a_coloured_attachment():
    from apps.slack.delivery import SlackBot

    calls = []

    class Client:
        def chat_postMessage(self, **kw):
            calls.append(("post", kw))
            return {"channel": "C1", "ts": "1"}

        def chat_update(self, **kw):
            calls.append(("update", kw))
            return {}

    bot = SlackBot.__new__(SlackBot)
    bot.client = Client()
    out = [cards.color_block("#FF0000"), {"type": "header", "text": {"type": "plain_text",
                                                                     "text": "T"}}]  # fmt: skip
    bot.post("C1", "Tornado Warning", out)
    kind, kw = calls[-1]
    assert "blocks" not in kw and kw["attachments"][0]["color"] == "#FF0000"
    assert kw["attachments"][0]["blocks"][0]["type"] == "header"
    bot.update("C1", "1", "Tornado Warning", out)
    assert calls[-1][1]["blocks"] == [] and calls[-1][1]["attachments"]
    bot.update("C1", "1", "Tornado Warning", out[1:])  # back to Classic
    assert calls[-1][1]["attachments"] == [] and calls[-1][1]["blocks"]
    stripped = cards.strip_images({"attachments": [{"blocks": [
        {"type": "image"}, {"type": "section", "accessory": {"type": "image"}}]}]})  # fmt: skip
    assert stripped == {"attachments": [{"blocks": [{"type": "section"}]}]}


@pytest.mark.urls("spotter.urls_admin")
def test_console(admin_client):
    page = admin_client.get(reverse("console:streams")).content.decode()
    assert "Alert cards" in page and "Card: coloured bar" in page
    admin_client.post(reverse("console:alert-cards-save"), {
        "layout": "classic", "small_maps": "thumbnail", "mention_inside": "on",
        "here_types": ["Tornado Warning", "Not a type"],
    })  # fmt: skip
    assert cards.get() == {"layout": "classic", "small_maps": "thumbnail",
                           "mention_inside": True, "here_types": ["Tornado Warning"]}  # fmt: skip


def test_member_opt_in(client, django_user_model):
    me = django_user_model.objects.create_user("me", password="x")
    client.force_login(me)
    assert "@-mention me" not in client.get(reverse("places-tracking")).content.decode()
    cards.save({"mention_inside": True})
    assert "@-mention me" in client.get(reverse("places-tracking")).content.decode()
    client.post(reverse("account_tracking"), {"alerts_form": "1", "slack_mention_inside": "on",
                                              "my_alerts_stale_minutes": "60"})  # fmt: skip
    me.refresh_from_db()
    assert me.slack_mention_inside


def test_a_refused_card_still_goes_out_without_the_bar():
    from slack_sdk.errors import SlackApiError

    from apps.slack.delivery import SlackBot

    calls = []

    class Client:
        def chat_postMessage(self, **kw):
            calls.append(kw)
            if kw.get("attachments"):
                raise SlackApiError("bad", {"ok": False, "error": "invalid_attachments"})
            return {"channel": "C1", "ts": "1"}

    bot = SlackBot.__new__(SlackBot)
    bot.client = Client()
    bot._sleep = lambda s: None
    out = [cards.color_block("#FF0000", "<!here> Tornado Warning"),
           {"type": "header", "text": {"type": "plain_text", "text": "T"}},
           {"type": "section", "text": {"type": "mrkdwn", "text": "facts"}}]  # fmt: skip
    assert bot.post("C1", "🌪️ Tornado Warning — Jefferson", out).ts == "1"
    last = calls[-1]
    assert "attachments" not in last and last["text"] == "🌪️ Tornado Warning — Jefferson"
    assert last["blocks"][0]["text"]["text"] == "<!here> Tornado Warning"
    assert last["blocks"][-1]["text"]["text"] == "facts"


def test_inside_now_comes_last_and_card_maps_go_by_url(settings, tmp_path):
    import os
    import time

    from apps.slack import maps, relay
    from apps.slack.models import DeliveryMethod

    alert = tornado()
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, IMAGE,
                                      inside="*Inside now*: Alice")  # fmt: skip
    assert out[-1]["text"]["text"] == "*Inside now*: Alice" and out[-2]["type"] == "divider"
    settings.MEDIA_ROOT = str(tmp_path)

    class Bot:
        def upload_png(self, png, title):
            return "FUPLOADED"

    assert relay._image(Bot(), DeliveryMethod.BOT, b"png", "t") == {"slack_file_id": "FUPLOADED"}
    assert relay._image(Bot(), DeliveryMethod.BOT, b"png", "t", card=True)["image_url"].startswith(
        "https://sss.example/relay-maps/"
    )
    cards.save({"layout": "classic"})
    assert relay._image(Bot(), DeliveryMethod.BOT, b"png", "t", card=True) == {
        "slack_file_id": "FUPLOADED"
    }
    old = next((tmp_path / "relay-maps").glob("*.png"))
    os.utime(old, (time.time() - 61 * 86400,) * 2)
    assert maps.purge_published() == 1 and not old.exists()


def test_buttons_high_and_inside_as_a_table(django_user_model):
    from slack_sdk.errors import SlackApiError

    from apps.slack.delivery import SlackBot

    config.save(enabled=True, audience="signed_in", alert_slack=True)
    alice = django_user_model.objects.create_user("alice", password="x", first_name="Al|ce",
                                                  callsign="K4AAA")  # fmt: skip
    from apps.accounts.models import UserPresence

    UserPresence.objects.create(user=alice, location=IN, located_at=timezone.now(),
                                status="mobile", tracking=True)  # fmt: skip
    alert = tornado()
    table = inside.slack_table(alert)
    assert "| Name | Callsigns | Location from | As of |" in table
    assert f"[Al\\|ce](https://sss.example/people/{alice.pk}/)" in table and "K4AAA" in table
    listed = inside.slack_text(alert)
    _text, out = blocks.alert_message(alert, alert.latest_version, Action.NEW, IMAGE,
                                      inside=listed, inside_table=table)  # fmt: skip
    kinds = [b["type"] for b in out]
    assert kinds[1:5] == ["header", "image", "section", "actions"]  # all above the fold
    assert out[-1] == {"type": "markdown", "text": table}

    calls = []

    class Client:
        def chat_postMessage(self, **kw):
            calls.append(kw)
            if any(b["type"] == "markdown" for b in kw["attachments"][0]["blocks"]):
                raise SlackApiError("no", {"ok": False, "error": "invalid_attachments"})
            return {"channel": "C1", "ts": "1"}

    bot = SlackBot.__new__(SlackBot)
    bot.client = Client()
    bot._sleep = lambda s: None
    bot.post("C1", "Tornado Warning", out)
    sent = calls[-1]["attachments"][0]
    assert sent["color"] and sent["blocks"][-1]["text"]["text"] == listed  # list, still a card
    assert "_plain" not in calls[-1]
