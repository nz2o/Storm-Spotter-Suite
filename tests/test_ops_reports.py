"""Operations reports (FR-72 to FR-75): alert relay, moderation, spotter training."""

import csv
import io
from datetime import date, timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.reports.models import ContentFlag
from apps.slack.models import RelayStream, SlackPost
from apps.stats import moderation, relay, training
from apps.stats.period import Period

from .test_live_map import make_alert
from .test_nets import make_report, person

pytestmark = pytest.mark.django_db
TZ = "America/Chicago"


def period():
    today = timezone.localdate()
    return Period.from_query(
        {"from": (today - timedelta(days=7)).isoformat(),
         "to": (today + timedelta(days=1)).isoformat()}, TZ,
    )  # fmt: skip


def post(alert=None, action="new", delay=60, ok=True, error="", stream="alerts", **extra):
    now = timezone.now()
    return SlackPost.objects.create(
        posted_at=now, stream=RelayStream.objects.get(code=stream), delivery_method="bot",
        action=action, alert=alert, succeeded=ok, error=error,
        source_issued_at=now - timedelta(seconds=delay) if delay is not None else None,
        **extra,
    )  # fmt: skip


# --- alert relay (FR-74) ------------------------------------------------------------------


def test_relay_counts_delay_and_failures():
    tor = make_alert("Tornado Warning", "tor-1")
    svr = make_alert("Severe Thunderstorm Warning", "svr-1")
    post(tor, "new", 30)
    post(tor, "updated", 90)
    post(tor, "cancelled", 600)
    post(svr, "new", 120)
    post(svr, "new", None, ok=False, error="channel_not_found")
    post(svr, "manual", 99999)  # a re-post: counted, not timed
    post(None, "test", 5)  # tests are left out
    rows = relay.posts(period())
    assert len(rows) == 6
    s = relay.summary(rows)
    assert s["sent"] == 5 and s["failed"] == 1
    assert dict(s["actions"]) == {"new": 2, "updated": 1, "cancelled": 1, "expired": 0, "manual": 1}
    assert s["timing"]["n"] == 4 and s["timing"]["median"] == 105 and s["timing"]["max"] == 600
    assert s["timing"]["max_text"] == "10 min"
    events = {g["name"]: g for g in s["events"]}
    assert events["Tornado Warning"]["subjects"] == 1 and events["Tornado Warning"]["posts"] == 3
    assert events["Severe Thunderstorm Warning"]["failed"] == 1
    assert s["slowest"][0]["latency"] == 600
    assert s["failures"][0]["error"] == "channel_not_found"
    assert s["streams"][0]["label"].startswith("NWS watches")


def test_relay_csv_is_local_time_and_safe():
    tor = make_alert("Tornado Warning", "=cmd|' /C calc'!A0")
    post(tor, "new", 45)
    text = relay.to_csv(relay.posts(period()), period())
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][:3] == ["Posted", "Stream", "Action"]
    assert rows[1][6] == "45" and rows[1][8] == "yes"
    assert rows[1][4].startswith("'=")  # formula made safe


def test_human_durations():
    assert [relay.human(v) for v in (None, 12, 300, 7200, 200000)] == [
        "—",
        "12 s",
        "5 min",
        "2.0 h",
        "2.3 days",
    ]


# --- moderation (FR-73) -------------------------------------------------------------------


def test_moderation_queue_times_and_reasons():
    mod = person("mod", "K4MOD")
    now = timezone.now()
    make_report(submitted_by=None, moderation_status="pending")
    done = make_report(submitted_by=None, moderation_status="approved", moderated_by=mod,
                       moderated_at=now)  # fmt: skip
    type(done).objects.filter(pk=done.pk).update(created_at=now - timedelta(minutes=30))
    make_report(rejected_at=now, rejected_reason="False report: not near the storm")
    make_report(rejected_at=now, rejected_reason="False report")
    make_report(rejected_at=now, rejected_reason="Code of Conduct: Harassment or targeting someone")
    make_report(rejected_at=now, rejected_reason="Spam", is_test=True, test_of="x")  # left out
    flagged = make_report()
    ContentFlag.objects.create(report=flagged, flagged_by=mod, flagged_at=now - timedelta(hours=2),
                               reason="false", outcome="dismissed", decided_at=now)  # fmt: skip
    ContentFlag.objects.create(report=flagged, flagged_by=None, flagged_at=now, reason="media")
    q = moderation.queue()
    assert q["pending"] == 1 and q["flags"] == 1
    rows = moderation.rows(period())
    s = moderation.summary(rows, period())
    assert s["submitted"] == 2 and s["approved"] == 1 and s["mod_timing"]["median"] == 30
    assert dict(s["rejection_categories"]) == {
        "False report": 2,
        "Code of Conduct: Harassment or targeting someone": 1,
    }
    reasons = {r[0]: r for r in s["flag_reasons"]}
    assert reasons["False or misleading report"][3] == 1  # dismissed
    assert reasons[ContentFlag.Reason.MEDIA.label][4] == 1  # still open
    assert s["flag_timing"]["median_text"] == "2.0 h"
    text = moderation.to_csv(rows, period())
    assert text.splitlines()[0].startswith("Kind,Report,Hazard")


# --- spotter training (FR-72) -------------------------------------------------------------


def test_training_status_and_settings():
    today = date(2026, 12, 17)
    cfg = {"valid_years": 2, "soon_days": 90}
    assert training.status_of(None, today, cfg) == ("none", None)
    assert training.status_of(date(2024, 12, 1), today, cfg)[0] == "overdue"
    assert training.status_of(date(2025, 1, 31), today, cfg)[0] == "soon"
    assert training.status_of(date(2026, 6, 1), today, cfg) == ("current", date(2028, 6, 1))
    assert training.status_of(date(2024, 2, 29), today, {**cfg, "valid_years": 1})[1] == date(
        2025, 2, 28
    )
    assert training.get() == training.DEFAULTS
    training.save(valid_years=3, soon_days=7)  # 7 isn't a choice: kept as it was
    assert training.get() == {"valid_years": 3, "soon_days": 90}


def test_training_rows_who_is_listed():
    today = timezone.localdate()
    old = person("old", "K4OLD")
    old.spotter_training_latest = today - timedelta(days=800)
    old.save()
    fresh = person("new", "K4NEW")
    fresh.spotter_training_first = fresh.spotter_training_latest = today - timedelta(days=30)
    fresh.save()
    untrained = person("unt", "K4UNT")
    make_report(submitted_by=untrained)  # reports without training: listed
    person("idle", "K4IDL")  # nothing at all: not listed
    rows = training.rows()
    by = {r["callsign"]: r for r in rows}
    assert set(by) == {"K4OLD", "K4NEW", "K4UNT"}
    assert by["K4OLD"]["status"] == "overdue" and "ago" in by["K4OLD"]["due_text"]
    assert by["K4NEW"]["status"] == "current" and by["K4UNT"]["status"] == "none"
    assert [r["callsign"] for r in rows][0] == "K4OLD"  # overdue first
    assert [r["callsign"] for r in training.rows(status="none")] == ["K4UNT"]
    text = training.to_csv(rows, TZ)
    assert "Overdue" in text and "No training recorded" in text


# --- pages and who sees them --------------------------------------------------------------


def test_who_sees_which_report(client):
    admin = person("boss", "K4BOS")
    admin.groups.add(Group.objects.get(name="administrator"))
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    plain = person("plain", "KD4PLN")

    ncs = person("ncs", "K4NCS")
    ncs.groups.add(Group.objects.get(name="net_control"))

    # Owner request 2026-12-18: alert relay public; moderation for moderators and
    # administrators; spotter training for moderators, Net control and administrators.
    assert client.get("/stats/relay/").status_code == 200  # signed out
    assert 'href="/stats/"' in client.get("/").content.decode()  # and in the top bar
    for url in ("/stats/moderation/", "/stats/training/"):
        assert client.get(url).status_code == 403
    client.force_login(plain)
    assert client.get("/stats/relay/").status_code == 200
    for url in ("/stats/moderation/", "/stats/training/", "/stats/activity/"):
        assert client.get(url).status_code == 403

    client.force_login(ncs)
    assert client.get("/stats/moderation/").status_code == 403
    page = client.get("/stats/training/").content.decode()
    assert ">Spotter training<" in page and "Training is current for" not in page  # no settings
    assert client.get("/stats/activity/").status_code == 200

    client.force_login(mod)
    assert client.get("/stats/").url == "/stats/activity/"
    page = client.get("/stats/moderation/").content.decode()
    assert "Waiting now" in page and ">Alert relay<" in page
    assert client.get("/stats/training/").status_code == 200
    assert client.get("/stats/moderation.csv")["Content-Type"].startswith("text/csv")

    client.force_login(admin)
    for url, text in (
        ("/stats/relay/", "By stream"),
        ("/stats/moderation/", "Code of Conduct flags"),
        ("/stats/training/", "Training is current for"),
    ):
        page = client.get(url).content.decode()
        assert text in page or "Nothing was sent" in page, url
        assert ">Spotter training<" in page
    for url in ("/stats/relay.csv", "/stats/training.csv?status=overdue"):
        assert client.get(url).status_code == 200
    response = client.post("/stats/training/settings/", {"valid_years": "3", "soon_days": "30"})
    assert response.status_code == 302 and training.get()["valid_years"] == 3
    client.force_login(mod)
    assert client.post("/stats/training/settings/", {"valid_years": "1"}).status_code == 403
