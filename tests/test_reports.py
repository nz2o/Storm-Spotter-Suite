"""Spotter reports: who can report, the submit endpoint, Slack relay, admin delete rules."""

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.test import override_settings
from django.utils import timezone

from apps.accounts import policies
from apps.accounts.models import User, UserPhone
from apps.core.crypto import encrypt
from apps.reports import views as report_views
from apps.reports.models import SpotterReport
from apps.slack import blocks as msg
from apps.slack import maps, relay
from apps.slack.models import RelayStream, SlackConfig, SlackPost

from .test_ingest_relay import FakeBot

pytestmark = pytest.mark.django_db
PASSWORD = "a-Long-test-passphrase-42"  # noqa: S105


@pytest.fixture(autouse=True)
def no_celery(monkeypatch):
    calls = []
    monkeypatch.setattr(report_views, "_relay", lambda pk: calls.append(pk))
    return calls


@pytest.fixture
def spotter():
    policies.sync_policies()
    user = User.objects.create_user(
        "pat",
        "pat@example.org",
        PASSWORD,
        first_name="Pat",
        last_name="Spotter",
        callsign="KD4PAT",
        emergency_contact_name="Lee",
        emergency_contact_phone="+12055550000",
    )
    UserPhone.objects.create(user=user, number="+12055551234", is_primary=True)
    policies.record_acceptances(user, policies.current_documents(), None)
    return user


def local_now(minutes_ago=5, zone="America/Chicago"):
    from zoneinfo import ZoneInfo

    when = timezone.now() - timedelta(minutes=minutes_ago)
    return when.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%dT%H:%M")


def payload(**overrides):
    """A complete report in the page's format: golf-ball hail seen from my location."""
    data = {
        "v": 2,
        "client_id": str(uuid.uuid4()),
        "acknowledged": True,
        "source": {"type": "self"},
        "location": {
            "mode": "device",
            "lat": 33.52,
            "lon": -86.81,
            "accuracy_m": 12.5,
            "comment": "Hwy 31 & Main",
        },
        "observed_local": local_now(),
        "time_zone": "America/Chicago",
        "category": "severe",
        "observations": [{"kind": "hail", "method": "chart", "detail": "golf_ball"}],
        "notes": "Golf ball hail, lasted 5 min",
        "alert_id": None,
    }
    data.update(overrides)
    return data


def post(client, data):
    return client.post("/report/submit/", json.dumps(data), content_type="application/json")


# --- Who can report ----------------------------------------------------------------------------


def test_anonymous_sent_to_sign_in(client):
    response = client.get("/report/?alert=5")
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/?next=/report/")
    assert post(client, payload()).status_code == 403


def test_pending_user_sent_to_pending(client, spotter):
    User.objects.filter(pk=spotter.pk).update(approval_status="pending")
    client.force_login(spotter)
    assert client.get("/report/")["Location"] == "/accounts/pending/"


def test_incomplete_profile_sent_to_profile(client, spotter):
    User.objects.filter(pk=spotter.pk).update(emergency_contact_name="")
    client.force_login(spotter)
    response = client.get("/report/")
    assert response["Location"].startswith("/accounts/profile/?next=/report/")
    response = post(client, payload())
    assert response.status_code == 403 and response.json()["code"] == "profile"


def test_report_page_renders(client, spotter):
    client.force_login(spotter)
    body = client.get("/report/?alert=999999").content.decode()
    assert "Use my location" in body and "Send report" in body
    for label in [
        "Report source",
        "Cross streets",
        "Landmark",
        "Rotating wall cloud",
        "Golf ball",
        "Beaufort",
        "Non-severe",
        "Misc",
        "Call 911 first",
        "accurate and complete to the best of your knowledge",
    ]:
        assert label in body, label
    assert 'id="callsign"' not in body  # the callsign comes from the profile
    config = json.loads(
        body.split('id="report-config" type="application/json">')[1].split("</script>")[0]
    )
    assert config["timeZone"] == "America/Chicago" and config["alertId"] is None
    assert config["submitUrl"] == "/report/submit/"


# --- Submitting ---------------------------------------------------------------------------------


def test_submit_publishes_and_queues_relay(
    client, spotter, no_celery, django_capture_on_commit_callbacks
):
    client.force_login(spotter)
    data = payload()
    with django_capture_on_commit_callbacks(execute=True):
        response = post(client, data)
    assert response.status_code == 201, response.content
    report = SpotterReport.objects.get()
    assert report.moderation_status == "published"
    assert report.submitted_by == spotter and report.created_by == spotter
    assert str(report.magnitude) == "1.75" and report.hazard_id == "hail"
    assert report.category == "severe" and report.source == "self"
    assert report.observations.get().detail == "golf_ball"
    assert report.observed_tz == "America/Chicago" and report.acknowledged_at
    assert report.reporter_callsign == "KD4PAT"  # from the profile
    assert report.reporter_contact == ""  # never stored for account holders
    assert (round(report.location.y, 2), round(report.location.x, 2)) == (33.52, -86.81)
    assert report.location_source == "device" and report.location_accuracy_m == 12
    assert no_celery == [report.pk]


def test_resend_is_idempotent(client, spotter, no_celery, django_capture_on_commit_callbacks):
    client.force_login(spotter)
    data = payload()
    with django_capture_on_commit_callbacks(execute=True):
        assert post(client, data).status_code == 201
        again = post(client, data)
    assert again.status_code == 200 and again.json()["client_id"] == data["client_id"]
    assert SpotterReport.objects.count() == 1
    assert len(no_celery) == 1


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"category": "volcano"}, "category"),
        ({"observations": []}, "observations"),
        ({"observations": [{"kind": "hail", "method": "measured", "value": "40"}]}, "obs_hail"),
        ({"observations": [{"kind": "hail", "method": "measured", "value": "abc"}]}, "obs_hail"),
        ({"location": {"mode": "device", "lat": None, "lon": 1}}, "location"),
        ({"location": {"mode": "device", "lat": 123, "lon": 1}}, "location"),
        ({"location": {"mode": "teleport"}}, "location"),
        ({"observed_local": "2020-01-01T00:00"}, "observed_at"),
        ({"observed_local": local_now(minutes_ago=-120)}, "observed_at"),
        ({"client_id": "nope"}, "__all__"),
        ({"acknowledged": False}, "acknowledged"),
    ],
)
def test_validation(client, spotter, override, field):
    client.force_login(spotter)
    response = post(client, payload(**override))
    assert response.status_code == 400
    assert field in response.json()["errors"], response.json()
    assert not SpotterReport.objects.exists()


def test_observations_from_another_group_are_ignored(client, spotter):
    client.force_login(spotter)
    obs = [
        {"kind": "flooding", "detail": "over_road"},
        {"kind": "rain", "value": "2", "detail": "1h"},  # non-severe: dropped
    ]
    assert post(client, payload(observations=obs)).status_code == 201
    report = SpotterReport.objects.get()
    assert [o.kind for o in report.observations.all()] == ["flooding"]
    assert report.magnitude is None and report.hazard_id == "flooding"


def test_rate_limit(client, spotter):
    from apps.core.models import RateLimitHit
    from apps.reports import config

    config.save(reports_per_hour=2)  # Config → Reports
    client.force_login(spotter)
    assert post(client, payload()).status_code == 201
    assert post(client, payload()).status_code == 201
    response = post(client, payload())
    assert response.status_code == 429
    hit = RateLimitHit.objects.get()
    assert (hit.side, hit.name, hit.hits, hit.last_detail) == (
        "site",
        "report_submit",
        1,
        spotter.username,
    )


def test_csrf_enforced():
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    response = client.post("/report/submit/", "{}", content_type="application/json")
    assert response.status_code == 403


def test_recent_and_mine(client, spotter):
    client.force_login(spotter)
    post(
        client,
        payload(location={"mode": "map_tap", "lat": 33.3, "lon": -86.8, "comment": "Pelham"}),
    )
    assert "Pelham" in client.get("/reports/recent/").content.decode()
    assert "Pelham" in client.get("/reports/mine/").content.decode()
    assert "Send a report" in client.get("/").content.decode()


def test_service_worker_served_in_report_scope(client):
    response = client.get("/report/sw.js")
    assert response.status_code == 200
    body = response.content.decode()
    assert "__ASSETS__" not in body and '"/report/"' in body


# --- Slack -------------------------------------------------------------------------------------


@pytest.fixture
def bot(monkeypatch):
    fake = FakeBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    monkeypatch.setattr(maps, "render_point_png", lambda point, color="#FF00FF", icon=None: b"png")
    config = SlackConfig.objects.get(id=1)
    config.delivery_method = "bot"
    config.bot_token_encrypted = encrypt("xoxb-test")
    config.save()
    RelayStream.objects.filter(code="spotter").update(is_enabled=True, channel_id="C0SPOT")
    return fake


def test_relay_posts_once_unconfirmed(client, spotter, bot):
    client.force_login(spotter)
    post(client, payload())
    report = SpotterReport.objects.get()
    assert relay.relay_spotter_report(report.pk) == "new"
    assert relay.relay_spotter_report(report.pk) == "skip"
    posts = [c for c in bot.calls if c[0] == "post"]
    assert len(posts) == 1
    _, channel, text, *_ = posts[0]
    assert channel == "C0SPOT" and text.startswith("Spotter report: ")
    assert "555" not in text and "pat@example.org" not in text
    assert SlackPost.objects.get(spotter_report=report).succeeded


def test_relay_skips_when_stream_off(client, spotter, bot):
    RelayStream.objects.filter(code="spotter").update(is_enabled=False)
    client.force_login(spotter)
    post(client, payload())
    assert relay.relay_spotter_report(SpotterReport.objects.get().pk) == "skip"


def test_spotter_message_blocks():
    alert = SimpleNamespace(
        event_type=SimpleNamespace(emoji="⛈️", name="Severe Thunderstorm Warning"),
        area_desc="Jefferson, AL",
        office_id="BMX",
        latest_version_id=1,
        latest_version=SimpleNamespace(raw={}),
        warning_id="KBMX.SV.W.0042",
        status="active",
        ends_at=None,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    report = SimpleNamespace(
        hazard=SimpleNamespace(label="Hail", magnitude_unit="in"),
        magnitude=__import__("decimal").Decimal("1.75"),
        location=SimpleNamespace(x=-86.8, y=33.5),
        location_text="Hwy 31 & Main",
        reporter_callsign="KD4PAT",
        reporter_name="Pat Spotter",
        notes="",
        observed_at=timezone.now(),
        alert=alert,
    )
    text, blocks = msg.spotter_report_message(report)
    flat = json.dumps(blocks, ensure_ascii=False)
    assert "*Spotter report* — not an official NWS report" in flat
    assert "HAIL 1.75 in — Hwy 31 & Main" in flat
    assert "In response to:* ⛈️ Severe Thunderstorm Warning — Jefferson, AL (BMX)" in flat
    assert "*Warning ID:* `KBMX.SV.W.0042` · In effect until" in flat
    assert "link on this Severe Thunderstorm Warning" in flat
    assert text.endswith("(re: Severe Thunderstorm Warning KBMX.SV.W.0042)")
    assert "KD4PAT Pat Spotter" in flat

    alert.status = "expired"
    flat = json.dumps(msg.spotter_report_message(report)[1], ensure_ascii=False)
    assert "· Expired " in flat


def test_relay_lists_warnings_covering_the_report(client, spotter, bot, monkeypatch):
    from .test_live_map import make_alert

    linked = make_alert("Tornado Warning", "KBMX.TO.W.0007.2026")
    linked.vtec_phenomenon, linked.vtec_significance, linked.vtec_etn = "TO", "W", 7
    linked.save()
    other = make_alert("Severe Thunderstorm Warning", "KBMX.SV.W.0042.2026")
    other.vtec_phenomenon, other.vtec_significance, other.vtec_etn = "SV", "W", 42
    other.save()
    make_alert("Tornado Watch", "KWNS.TO.A.0100.2026")  # a watch, not listed
    sent = []
    real_send = relay._send
    monkeypatch.setattr(relay, "_send", lambda *a, **k: sent.append(a) or real_send(*a, **k))
    client.force_login(spotter)
    post(client, payload(alert_id=linked.pk))
    relay.relay_spotter_report(SpotterReport.objects.get().pk)
    flat = json.dumps(sent[0][4], ensure_ascii=False)
    assert "In response to:* " in flat and "`KBMX.TO.W.0007`" in flat
    assert "inside active warning(s)" in flat and "`KBMX.SV.W.0042`" in flat
    assert "TO.A" not in flat


@override_settings(PUBLIC_BASE_URL="https://spotter.example.org")
def test_alert_report_link_toggle():
    stream = RelayStream.objects.get(code="alerts")
    alert = SimpleNamespace(pk=42)
    assert relay._report_url(stream, alert) == "https://spotter.example.org/report/?alert=42"
    stream.include_report_link = False
    assert relay._report_url(stream, alert) is None


# --- Deleting (FR-118) ---------------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_only_administrators_delete_reports(client, spotter):
    from apps.reports.admin import SpotterReportAdmin
    from apps.reports.models import SpotterReport as SR

    request = SimpleNamespace(user=None)
    admin_obj = SpotterReportAdmin(SR, None)
    moderator = User.objects.create_user("mod", "mod@example.org", PASSWORD, is_staff=True)
    moderator.groups.add(Group.objects.get(name="moderator"))
    from django.contrib.auth.models import Permission

    moderator.user_permissions.add(Permission.objects.get(codename="delete_spotterreport"))
    request.user = User.objects.get(pk=moderator.pk)
    assert not admin_obj.has_delete_permission(request)
    boss = User.objects.create_superuser("boss", "boss@example.org", PASSWORD)
    request.user = boss
    assert admin_obj.has_delete_permission(request)


# --- Test reports (filed from a TEST alert post) -----------------------------------------------


def test_test_report_is_stored_and_shown_as_test(client, spotter):
    from apps.alerts.models import EventType
    from apps.core.mapdata import report_feature

    tornado = EventType.objects.get(name="Tornado Warning")
    client.force_login(spotter)
    page = client.get(f"/report/?test={tornado.pk}").content.decode()
    assert "TEST — Reporting for: Tornado Warning (test)" in page
    assert f'"testEvent": {tornado.pk}' in page

    assert post(client, payload(test_event=tornado.pk, alert_id=999)).status_code == 201
    report = SpotterReport.objects.get()
    assert report.is_test and report.test_of == "Tornado Warning (test)"
    assert report.alert is None
    assert report_feature(report)["properties"]["test"] is True
    assert "TEST" in client.get("/reports/recent/").content.decode()
    assert "Tornado Warning (test)" in client.get("/reports/mine/").content.decode()


def test_normal_report_is_not_a_test(client, spotter):
    client.force_login(spotter)
    post(client, payload())
    report = SpotterReport.objects.get()
    assert not report.is_test and report.test_of == ""


def test_test_report_posted_as_test(client, spotter, bot, monkeypatch):
    from apps.alerts.models import EventType

    from .test_test_messages import tiny_png

    monkeypatch.setattr(
        maps, "render_point_png", lambda point, color="#FF00FF", icon=None: tiny_png()
    )
    stamped = []
    real_stamp = maps.stamp_test
    monkeypatch.setattr(maps, "stamp_test", lambda png: stamped.append(1) or real_stamp(png))
    sent = []
    real_send = relay._send
    monkeypatch.setattr(relay, "_send", lambda *a, **k: sent.append(a) or real_send(*a, **k))
    tornado = EventType.objects.get(name="Tornado Warning")
    client.force_login(spotter)
    post(client, payload(test_event=tornado.pk))
    assert relay.relay_spotter_report(SpotterReport.objects.get().pk) == "new"
    (stream, _method, _transport, text, blocks) = sent[0][:5]
    channel = stream.channel_id
    assert channel == "C0SPOT" and text.startswith("TEST MESSAGE ONLY — Spotter report: ")
    assert blocks[0]["type"] == "header"
    assert "this is not a real spotter report" in blocks[-1]["text"]["text"]
    flat = json.dumps(blocks, ensure_ascii=False)
    assert "In response to:* TEST Tornado Warning (test)" in flat
    assert "*Warning ID:* TEST (not a real warning)" in flat
    assert stamped


def test_alert_post_shows_warning_id():
    from .test_live_map import make_alert

    alert = make_alert("Tornado Warning", "KBMX.TO.W.0007.2026")
    alert.vtec_phenomenon, alert.vtec_significance, alert.vtec_etn = "TO", "W", 7
    assert alert.warning_id == "KBMX.TO.W.0007"
    _, blocks = msg.alert_message(alert, alert.latest_version, "new")
    assert "ID `KBMX.TO.W.0007`" in json.dumps(blocks)
    alert.vtec_etn = None
    assert alert.warning_id == ""


def test_report_snapshots_trained_status(client, spotter, bot, monkeypatch):
    from apps.accounts.approval import set_trained_spotter

    boss = User.objects.create_superuser("boss2", "b2@example.org", PASSWORD)
    set_trained_spotter(spotter, boss, True)
    client.force_login(spotter)
    post(client, payload())
    report = SpotterReport.objects.get()
    assert report.reporter_trained
    set_trained_spotter(spotter, boss, False)  # later changes don't rewrite the report
    report.refresh_from_db()
    assert report.reporter_trained
    sent = []
    real_send = relay._send
    monkeypatch.setattr(relay, "_send", lambda *a, **k: sent.append(a) or real_send(*a, **k))
    relay.relay_spotter_report(report.pk)
    assert "(🎓 trained spotter)" in json.dumps(sent[0][4], ensure_ascii=False)


def test_report_page_has_cancel_and_home_url(client, spotter):
    client.force_login(spotter)
    page = client.get("/report/").content.decode()
    assert 'id="cancel-report" href="/"' in page and '"homeUrl": "/"' in page


def test_sent_report_shows_a_notice_on_the_home_page(client, spotter):
    client.force_login(spotter)
    assert post(client, payload()).status_code == 201
    home = client.get("/").content.decode()
    assert "Report sent: hail 1.75 in at" in home
    data = payload()
    post(client, data)
    client.get("/")
    post(client, data)  # a resend of the same report adds no second notice
    assert "Report sent" not in client.get("/").content.decode()


def test_slack_post_marked_relayed_then_removed(client, spotter, bot):
    from apps.alerts.models import Office
    from apps.nets import service
    from apps.nets.models import DispositionReason

    from .test_nets import SQUARE

    office = Office.objects.create(
        code="BMX", name="Birmingham", boundary=SQUARE, is_selected=True, is_primary=True
    )
    spotter.groups.add(Group.objects.get(name="net_control"))
    client.force_login(spotter)
    post(client, payload())
    report = SpotterReport.objects.get()
    relay.relay_spotter_report(report.pk)
    net = service.activate(spotter, "Net", [office])
    row = service.attach_report(net, report) or net.queue.get(report=report)
    service.disposition(net, spotter, row.pk, "relayed")
    assert relay.refresh_spotter_post(report.pk) == "updated"
    _, channel, ts, text = [c for c in bot.calls if c[0] == "update"][-1]
    assert channel == "C0SPOT" and text.startswith("Spotter report (relayed to NWS): ")
    service.undo_disposition(net, spotter, row.pk)
    service.disposition(
        net, spotter, row.pk, "rejected", reason=DispositionReason.objects.get(code="spam")
    )
    relay.refresh_spotter_post(report.pk)
    _, _, _, text = [c for c in bot.calls if c[0] == "update"][-1]
    assert text == "Spotter report removed by net control/admin"
