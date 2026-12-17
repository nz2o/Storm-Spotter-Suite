"""Distress calls (FR-163 to FR-166; owner request 2026-12-13)."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.accounts import distress, presence
from apps.accounts.models import DistressCall
from apps.aprs import messages as aprs_messages

from .test_nets import person

pytestmark = pytest.mark.django_db


class Bot:
    def __init__(self):
        self.sent = []

    def post(self, channel, text, blocks, thread_ts=None, reply_broadcast=False):
        self.sent.append({"channel": channel, "text": text, "thread": thread_ts,
                          "broadcast": reply_broadcast})  # fmt: skip
        return SimpleNamespace(channel_id="C0SOS", ts=f"1.{len(self.sent)}")


@pytest.fixture
def bot(monkeypatch):
    fake = Bot()
    monkeypatch.setattr(aprs_messages, "_bot", lambda: fake)
    # Posted straight away (in the app, after the transaction commits, by the worker).
    monkeypatch.setattr(
        distress, "_later", lambda call, event, text="": distress.post(call.pk, event, text)
    )
    distress.save(slack_channel="C0SOS")
    return fake


def live(user, lat=33.4, lon=-86.8):
    presence.update(user, status="mobile", tracking=True, lat=lat, lon=lon)


def test_raise_where_and_one_open():
    pat = person("pat", "KD4PAT")
    live(pat)
    call = distress.raise_call(pat, "pan", "Stuck in high water")
    assert call.location_source == "live" and round(call.location.y, 1) == 33.4
    again = distress.raise_call(pat, "mayday", "Water rising")  # upgrades the open one
    assert again.pk == call.pk and DistressCall.objects.get().kind == "mayday"
    with pytest.raises(distress.DistressProblem):
        distress.raise_call(pat, "help", "")
    # No live position: Home, else the ZIP centre.
    sam = person("sam", "KD4SAM")
    sam.zip_location = Point(-86.7, 33.2, srid=4326)
    sam.save(update_fields=["zip_location"])
    assert distress.raise_call(sam, "pan").location_source == "zip"


def test_only_approved_people_can_raise():
    pending = person("new", "KD4NEW")
    pending.approval_status = "pending"
    pending.save(update_fields=["approval_status"])
    with pytest.raises(distress.DistressProblem):
        distress.raise_call(pending, "mayday")
    distress.save(enabled=False)
    with pytest.raises(distress.DistressProblem):
        distress.raise_call(person("pat", "KD4PAT"), "mayday")


def test_who_sees_it():
    pat, sam, ncs = person("pat", "KD4PAT"), person("sam", "KD4SAM"), person("ncs", "K4NCS", True)
    live(pat)
    distress.raise_call(pat, "mayday", "Trapped")
    names = lambda u: [f["properties"]["name"] for f in distress.features(u)["features"]]  # noqa: E731
    assert names(sam) == names(ncs) == [pat.display_name]
    assert distress.features(pat)["features"][0]["properties"]["mine"]
    distress.save(visibility="responders")
    assert (
        names(sam) == [] and names(ncs) == [pat.display_name] and names(pat) == [pat.display_name]
    )
    boss = person("boss", "K4BOS")
    boss.groups.add(Group.objects.get(name="administrator"))
    assert distress.is_responder(boss)


def test_follows_live_position_and_records_whatever_the_mode(bot):
    presence.save_config(record_mode="net")  # positions only while checked in to a net…
    pat = person("pat", "KD4PAT")
    presence.update(pat, status="mobile", tracking=True)
    assert not presence.records(pat)
    distress.raise_call(pat, "mayday")
    assert presence.records(pat)  # …but always while a distress call is open
    p = presence.get(pat)
    p.located_at = timezone.now() - timedelta(minutes=10)
    p.save()
    live(pat, 33.40, -86.80)
    call = DistressCall.objects.get()
    assert call.location_source == "live" and round(call.location.y, 2) == 33.40
    # The Slack thread gets the move (far enough, not too soon).
    assert any("has moved" in m["text"] for m in bot.sent)
    sent = len(bot.sent)
    p = presence.get(pat)
    p.located_at = timezone.now() - timedelta(minutes=2)
    p.save()
    live(pat, 33.401, -86.80)  # ~100 m and too soon: not posted
    assert len(bot.sent) == sent


def test_slack_thread_and_closing(bot):
    pat = person("pat", "KD4PAT")
    live(pat)
    call = distress.raise_call(pat, "pan", 'Car in "ditch"')
    first = bot.sent[0]
    assert first["channel"] == "C0SOS" and first["thread"] is None
    assert (
        "PAN-PAN" in first["text"]
        and "KD4PAT" in first["text"]
        and "google.com/maps" in first["text"]
    )
    assert "call 911" in first["text"]
    call.refresh_from_db()
    assert call.slack_ts == "1.1"
    distress.add_update(call, pat, "Tow truck 30 min out")
    assert bot.sent[-1]["thread"] == "1.1" and "Tow truck" in bot.sent[-1]["text"]
    with pytest.raises(distress.DistressProblem):
        distress.cancel(call, pat, "  ")  # a reason is required
    distress.cancel(call, pat, "Help arrived")
    last = bot.sent[-1]
    assert last["thread"] == "1.1" and last["broadcast"] and "Help arrived" in last["text"]
    call.refresh_from_db()
    assert not call.is_open and call.cancel_reason == "Help arrived"  # kept as a record
    assert distress.features(pat)["features"] == []


def test_webhook_fallback(monkeypatch, django_capture_on_commit_callbacks):
    from apps.core.crypto import encrypt
    from apps.slack import relay

    sent = []
    monkeypatch.setattr(aprs_messages, "_bot", lambda: None)

    def hook(url):
        return SimpleNamespace(post=lambda t, b: sent.append((url, t)))

    monkeypatch.setattr(relay, "make_webhook", hook)
    distress.save(webhook_encrypted=encrypt("https://hooks.slack.com/services/T/B/x"))
    pat = person("pat", "KD4PAT")
    with django_capture_on_commit_callbacks(execute=True):
        call = distress.raise_call(pat, "mayday", "Trapped")
    with django_capture_on_commit_callbacks(execute=True):
        distress.cancel(call, pat, "Rescued")
    assert [s[0] for s in sent] == ["https://hooks.slack.com/services/T/B/x"] * 2
    assert "MAYDAY" in sent[0][1] and "Rescued" in sent[1][1]


def test_top_bar_and_views(client, django_capture_on_commit_callbacks):
    pat = person("pat", "KD4PAT")
    client.force_login(pat)
    page = client.get("/").content.decode()
    assert "distress-dialog" in page and "call 911 first" in page and '"distressUrl"' in page
    with django_capture_on_commit_callbacks(execute=True):
        client.post(
            "/distress/raise/", {"distress_kind": "mayday", "reason": "Trapped", "next": "/"}
        )
    assert DistressCall.objects.get().kind == "mayday"
    page = client.get("/").content.decode()
    assert "MAYDAY open" in page and "Close my distress call" in page
    client.post("/distress/update/", {"text": "On the roof"})
    assert DistressCall.objects.get().updates[0]["text"] == "On the roof"
    client.post("/distress/cancel/", {"reason": ""})
    assert DistressCall.objects.get().is_open  # no reason, not closed
    client.post("/distress/cancel/", {"reason": "Rescued"})
    assert not DistressCall.objects.get().is_open
    assert client.get("/map/distress/").json()["features"] == []
    client.logout()
    assert client.get("/map/distress/").json()["features"] == []
    assert "distress-dialog" not in client.get("/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_config_close_and_settings(admin_client, admin_user):
    pat = person("pat", "KD4PAT")
    call = distress.raise_call(pat, "pan", "Flat tire")
    page = admin_client.get("/config/distress/").content.decode()
    assert "Flat tire" in page and "Close it for them" in page
    admin_client.post(f"/config/distress/{call.pk}/close/", {"reason": "Reached by phone, safe"})
    call.refresh_from_db()
    assert not call.is_open and call.cancelled_by == admin_user
    admin_client.post("/config/distress/settings/", {
        "enabled": "on", "visibility": "responders", "slack_channel": "C0SOS",
        "update_minutes": "10", "update_metres": "250", "webhook": "https://example.com/x",
    })  # fmt: skip
    assert distress.get()["visibility"] == "approved"  # a bad webhook: nothing saved
    admin_client.post("/config/distress/settings/", {
        "enabled": "on", "visibility": "responders", "slack_channel": "C0SOS",
        "update_minutes": "10", "update_metres": "250",
    })  # fmt: skip
    cfg = distress.get()
    assert (cfg["visibility"], cfg["slack_channel"], cfg["update_minutes"]) == (
        "responders",
        "C0SOS",
        10,
    )
