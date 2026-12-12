"""Spotters editing their own reports (FR-66), Code of Conduct flags and moderation
(FR-106, FR-107)."""

import json
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.alerts.models import Office
from apps.nets import service
from apps.nets.models import LogEntry
from apps.reports import config as report_config
from apps.reports import editing, moderation
from apps.reports.models import CasualtyReport, ContentFlag, ReportEdit, SpotterReport
from apps.slack import relay

from .test_nets import SQUARE, person
from .test_reports import bot, payload, post, spotter  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    from apps.nets import tasks as net_tasks
    from apps.reports import tasks
    from apps.slack import tasks as slack_tasks

    monkeypatch.setattr(net_tasks.locate_station, "delay", lambda pk: None)
    monkeypatch.setattr(slack_tasks.refresh_spotter_post, "delay", lambda *a, **k: None)
    monkeypatch.setattr(slack_tasks.announce_report_edit, "delay", lambda *a, **k: None)
    monkeypatch.setattr(tasks.after_edit, "delay", lambda *a, **k: None)
    monkeypatch.setattr(slack_tasks.withdraw_spotter_post, "delay", lambda *a, **k: None)
    monkeypatch.setattr(slack_tasks.restore_spotter_post, "delay", lambda *a, **k: None)


def sent(client, user, **overrides):
    client.force_login(user)
    assert post(client, payload(**overrides)).status_code == 201
    return SpotterReport.objects.order_by("-pk").first()


def save(client, report, data):
    return client.post(
        f"/reports/{report.public_id}/edit/save/", json.dumps(data), content_type="application/json"
    )


def office():
    return Office.objects.create(
        code="BMX", name="Birmingham", boundary=SQUARE, is_selected=True, is_primary=True
    )


# --- Who and when ----------------------------------------------------------------------------


def test_owner_can_edit_within_the_window(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    status = editing.edit_status(report, spotter)
    assert status.ok and status.until == report.created_at + timedelta(minutes=120)
    other = person("other", "K4OTH")
    assert not editing.edit_status(report, other).ok
    later = report.created_at + timedelta(minutes=121)
    assert "over" in editing.edit_status(report, spotter, now=later).why
    report_config.save(edit_minutes=0)
    assert "off" in editing.edit_status(report, spotter).why


def test_net_secured_or_disposition_locks(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    bmx = office()
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [bmx])
    row = service.attach_report(net, report) or net.queue.get(report=report)
    assert editing.edit_status(report, spotter).ok
    service.disposition(net, ncs, row.pk, "relayed")
    assert "acted" in editing.edit_status(report, spotter).why
    report_config.save(edit_after_disposition="allow")
    assert editing.edit_status(report, spotter).ok
    service.secure(net, ncs)
    assert "secured" in editing.edit_status(report, spotter).why


def test_rejected_report_cannot_be_edited(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    report.rejected_at = timezone.now()
    report.save()
    assert not editing.edit_status(report, spotter).ok


# --- Editing -----------------------------------------------------------------------------------


def test_form_round_trip_changes_nothing(client, spotter):  # noqa: F811
    report = sent(
        client,
        spotter,
        casualties={"injuries": "1", "fatalities": "", "notes": "cut hand"},
        source={"type": "public", "name": "Jo", "phone": "205-555-0100"},
    )
    item = editing.item_for(report)
    hail = item["observations"][0]
    assert (hail["kind"], hail["method"], hail["detail"]) == ("hail", "chart", "golf_ball")
    assert item["casualties"]["injuries"] == 1 and item["source"]["name"] == "Jo"
    assert editing.apply_edit(report, spotter, item) is None
    assert not ReportEdit.objects.exists()


def test_edit_page_and_save(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    page = client.get(f"/reports/{report.public_id}/edit/").content.decode()
    assert f"Edit report #{report.pk}" in page and "Save changes" in page
    assert '"edit":' in page and "golf_ball" in page
    data = payload(
        observations=[{"kind": "hail", "method": "measured", "value": "2.5"}],
        notes="Bigger than I thought",
        casualties={"injuries": "2", "notes": "two hurt"},
    )
    r = save(client, report, data)
    assert r.status_code == 200 and r.json()["changed"]
    report.refresh_from_db()
    assert report.magnitude == 2.5 and report.notes == "Bigger than I thought"
    assert CasualtyReport.objects.get(report=report).injuries == 2
    edit = ReportEdit.objects.get()
    fields = {c["field"]: c for c in edit.changes}
    assert "What" in fields and fields["What"]["public"]
    assert not fields["Injuries / fatalities"]["public"]
    assert "Report #" in client.get("/reports/mine/").content.decode()
    # Nothing changed the second time.
    assert not save(client, report, data).json()["changed"]


def test_others_cannot_edit_and_bad_data_is_rejected(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    client.force_login(person("other", "K4OTH"))
    assert client.get(f"/reports/{report.public_id}/edit/").status_code == 404
    assert save(client, report, payload()).status_code == 404
    client.force_login(spotter)
    r = save(client, report, payload(observations=[]))
    assert r.status_code == 400 and "observations" in r.json()["errors"]
    report_config.save(edit_minutes=0)
    r = save(client, report, payload(notes="x"))
    assert r.status_code == 403 and r.json()["code"] == "locked"
    assert client.get(f"/reports/{report.public_id}/edit/").status_code == 302


def test_edit_keeps_alert_test_and_sender(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    SpotterReport.objects.filter(pk=report.pk).update(is_test=True, test_of="Tornado Warning")
    report.refresh_from_db()
    save(client, report, payload(notes="changed", test_event=None, alert_id=None))
    report.refresh_from_db()
    assert report.is_test and report.test_of == "Tornado Warning"
    assert report.submitted_by == spotter and report.reporter_callsign == "KD4PAT"


def test_typed_place_unchanged_keeps_geocode(client, spotter):  # noqa: F811
    from django.contrib.gis.geos import Point

    place = {"mode": "landmark", "landmark": "Oak Mtn", "city": "Pelham", "state": "AL"}
    report = sent(client, spotter, location=place)
    SpotterReport.objects.filter(pk=report.pk).update(
        location=Point(-86.7, 33.3, srid=4326), geocode_status="found", location_approximate=True
    )
    report.refresh_from_db()
    save(client, report, payload(location=place, notes="more"))
    report.refresh_from_db()
    assert report.geocode_status == "found" and report.location is not None
    save(client, report, payload(location={**place, "landmark": "Lake Purdy"}, notes="more"))
    report.refresh_from_db()
    assert report.geocode_status == "pending" and not report.location_approximate


# --- After an edit: net log and Slack -----------------------------------------------------------


def test_net_log_and_queue_mark_edits(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    bmx = office()
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [bmx])
    row = service.attach_report(net, report) or net.queue.get(report=report)
    report_config.save(edit_after_disposition="allow")
    service.disposition(net, ncs, row.pk, "relayed")
    client.force_login(spotter)
    save(client, report, payload(notes="Corrected", casualties={"injuries": "3"}))
    edit = ReportEdit.objects.get()
    service.note_report_edit(report, edit)
    entry = LogEntry.objects.get(kind="report_edited")
    assert "Notes" in entry.text and "injuries / fatalities changed" in entry.text
    assert "3 injured" not in entry.text  # casualty details stay out of the log
    client.force_login(ncs)
    queue = client.get(f"/net/{net.pk}/").content.decode()
    assert "EDITED AFTER" in queue


def test_slack_bot_redraws_and_threads_changes(client, spotter, bot):  # noqa: F811
    report = sent(client, spotter)
    relay.relay_spotter_report(report.pk)
    save(client, report, payload(notes="Corrected notes", casualties={"injuries": "4"}))
    edit = ReportEdit.objects.get()
    assert relay.announce_report_edit(report.pk, edit.pk) == "updated"
    update = [c for c in bot.calls if c[0] == "update"][-1]
    assert update[1] == "C0SPOT"
    reply = [c for c in bot.calls if c[0] == "post"][-1]
    _, channel, text, thread_ts, broadcast = reply
    assert thread_ts and not broadcast
    assert "Corrected notes" in text and "injur" not in text.lower()


def test_slack_skips_private_only_edits(client, spotter, bot):  # noqa: F811
    report = sent(client, spotter)
    relay.relay_spotter_report(report.pk)
    save(client, report, payload(casualties={"injuries": "4"}))
    edit = ReportEdit.objects.get()
    assert relay.announce_report_edit(report.pk, edit.pk) == "skip"


def test_edited_mark_in_slack_message(client, spotter):  # noqa: F811
    from apps.slack import blocks as msg

    report = sent(client, spotter)
    save(client, report, payload(notes="x"))
    text, blocks = msg.spotter_report_message(report)
    assert "edited by the sender" in json.dumps(blocks)


# --- Flags and moderation -------------------------------------------------------------------------


def test_anyone_can_flag_others_reports(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    viewer = person("viewer", "KD4VIE")
    client.force_login(viewer)
    detail = client.get(f"/reports/{report.public_id}/").content.decode()
    assert "Report a problem" in detail
    r = client.post(f"/reports/{report.public_id}/flag/", {"reason": "false", "next": "/"})
    assert r.status_code == 302
    client.post(f"/reports/{report.public_id}/flag/", {"reason": "false"})  # no duplicate
    assert ContentFlag.objects.filter(report=report).count() == 1
    client.post(f"/reports/{report.public_id}/flag/", {"reason": "other"})
    assert ContentFlag.objects.count() == 1  # "other" needs a note
    client.force_login(spotter)
    assert "Report a problem" not in client.get(f"/reports/{report.public_id}/").content.decode()
    with pytest.raises(moderation.ModerationError):
        moderation.flag(report, spotter, "false")


def test_moderators_hide_unhide_and_dismiss(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    viewer = person("viewer", "KD4VIE")
    moderation.flag(report, viewer, "media", "shows an injured person")
    client.force_login(viewer)
    assert client.get("/moderation/").status_code == 403
    assert (
        client.post(f"/moderation/{report.public_id}/hide/", {"reason": "media"}).status_code == 403
    )
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    client.force_login(mod)
    home = client.get("/").content.decode()
    assert "Moderation" in home and 'count-badge">1<' in home
    page = client.get("/moderation/").content.decode()
    assert "shows an injured person" in page
    client.post(f"/moderation/{report.public_id}/hide/", {"reason": "media"})
    report.refresh_from_db()
    assert report.rejected_at and report.rejected_reason.startswith("Code of Conduct")
    assert ContentFlag.objects.get().outcome == "hidden"
    assert str(report.public_id) not in client.get("/map/data/").content.decode()
    assert not editing.edit_status(report, spotter).ok
    client.post(f"/moderation/{report.public_id}/unhide/")
    report.refresh_from_db()
    assert report.rejected_at is None
    moderation.flag(report, viewer, "false")
    client.post(f"/moderation/{report.public_id}/dismiss/")
    assert ContentFlag.objects.filter(outcome="dismissed").count() == 1
    assert report.rejected_at is None


def test_unhide_only_what_moderation_hid(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    report.rejected_at, report.rejected_reason = timezone.now(), "Rejected (Spam)"
    report.save()
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    with pytest.raises(moderation.ModerationError):
        moderation.unhide(report, mod)


@pytest.mark.urls("spotter.urls_admin")
def test_config_reports_edit_settings(admin_client):
    page = admin_client.get("/config/reports/").content.decode()
    assert "Spotters can edit their own report for" in page
    admin_client.post(
        "/config/reports/",
        {
            "geocoders": "census",
            "default_tz": "America/Chicago",
            "edit_minutes": "30",
            "edit_after_disposition": "allow",
        },
    )
    cfg = report_config.get()
    assert (cfg["edit_minutes"], cfg["edit_after_disposition"], cfg["geocoders"]) == (
        30,
        "allow",
        "census",
    )


def test_moderator_controls_in_the_report_popup(client, spotter):  # noqa: F811
    report = sent(client, spotter)  # no flags
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    client.force_login(mod)
    popup = client.get(f"/reports/{report.public_id}/").content.decode()
    assert "report-moderation" in popup and "Hide report" in popup
    assert "Delete permanently" not in popup  # administrators only (FR-118)
    json_ = {"HTTP_ACCEPT": "application/json"}
    r = client.post(
        f"/moderation/{report.public_id}/hide/", {"reason": "false", "note": "x"}, **json_
    )
    assert r.json() == {"ok": True, "message": f"Report #{report.pk} hidden.", "deleted": False}
    report.refresh_from_db()
    assert report.rejected_at and moderation.hidden_by_moderation(report)
    assert "Unhide" in client.get(f"/reports/{report.public_id}/").content.decode()
    assert client.post(f"/moderation/{report.public_id}/delete/", **json_).status_code == 400
    client.force_login(spotter)  # not a moderator
    assert (
        "report-moderation"
        not in client.get(f"/reports/{sent(client, spotter).public_id}/").content.decode()
    )


def test_admin_deletes_from_the_popup(client, spotter):  # noqa: F811
    report = sent(client, spotter)
    boss = person("boss", "K4BOS")
    boss.groups.add(Group.objects.get(name="administrator"))
    client.force_login(boss)
    assert "Delete permanently" in client.get(f"/reports/{report.public_id}/").content.decode()
    r = client.post(f"/moderation/{report.public_id}/delete/", HTTP_ACCEPT="application/json")
    assert r.json()["deleted"] and not SpotterReport.objects.filter(pk=report.pk).exists()


def test_hide_withdraws_slack_and_unhide_reposts(client, spotter, bot, request):  # noqa: F811
    django_capture_on_commit_callbacks = request.getfixturevalue(
        "django_capture_on_commit_callbacks"
    )
    from apps.slack import tasks as slack_tasks

    report = sent(client, spotter)
    assert relay.relay_spotter_report(report.pk) == "new"
    first = [c for c in bot.calls if c[0] == "post"][0]
    mod = person("mod", "K4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    queued = []
    slack_tasks.withdraw_spotter_post.delay = lambda pk: queued.append(("withdraw", pk))
    slack_tasks.restore_spotter_post.delay = lambda pk: queued.append(("restore", pk))
    with django_capture_on_commit_callbacks(execute=True):
        moderation.hide(report, mod, "false")
    assert queued == [("withdraw", report.pk)]
    assert relay.withdraw_spotter_post(report.pk) == "cancelled"
    deletes = [c for c in bot.calls if c[0] == "delete"]
    assert deletes == [("delete", first[1], "1764400000.000001")]
    assert relay.withdraw_spotter_post(report.pk) == "skip"  # nothing left to delete
    with django_capture_on_commit_callbacks(execute=True):
        moderation.unhide(report, mod)
    assert queued[-1] == ("restore", report.pk)
    assert relay.restore_spotter_post(report.pk) == "new"  # posted again
    assert len([c for c in bot.calls if c[0] == "post"]) == 2
    assert relay.relay_spotter_report(report.pk) == "skip"  # once


def test_net_control_reject_deletes_slack_post(client, spotter, bot, request, monkeypatch):  # noqa: F811,E501
    """Owner decision 2026-12-10: net control's Reject deletes the Slack post (bot mode);
    undoing the rejection posts it again."""
    capture = request.getfixturevalue("django_capture_on_commit_callbacks")
    from apps.nets.models import DispositionReason
    from apps.slack import tasks as slack_tasks

    monkeypatch.setattr(slack_tasks.withdraw_spotter_post, "delay", relay.withdraw_spotter_post)
    monkeypatch.setattr(slack_tasks.restore_spotter_post, "delay", relay.restore_spotter_post)
    report = sent(client, spotter)
    relay.relay_spotter_report(report.pk)
    root = [c for c in bot.calls if c[0] == "post"][0]
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [office()])
    row = service.attach_report(net, report) or net.queue.get(report=report)
    with capture(execute=True):
        service.disposition(net, ncs, row.pk, "rejected",
                            reason=DispositionReason.objects.get(code="spam"))  # fmt: skip
    assert [c for c in bot.calls if c[0] == "delete"] == [("delete", root[1], "1764400000.000001")]
    assert not [c for c in bot.calls if c[0] == "update"]
    with capture(execute=True):
        service.undo_disposition(net, ncs, row.pk)
    assert len([c for c in bot.calls if c[0] == "post"]) == 2  # posted again
