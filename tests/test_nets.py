"""Nets (MVP2): who may start one, the service actions and their net log lines, the
report queue filled by area and time, disposition (FR-52, 53, 67, 125-130)."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.contrib.gis.geos import Point
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts import policies
from apps.accounts.models import User, UserPhone
from apps.alerts.models import Office
from apps.nets import access, attach, config, service
from apps.nets.models import (
    ChecklistTemplate,
    DispositionReason,
    LogEntry,
    Net,
    NetReport,
    Organization,
    Station,
)
from apps.reports.models import HazardType, SpotterReport

from .test_live_map import SQUARE, make_alert
from .test_reports import spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_geocode(monkeypatch):
    from apps.nets import tasks

    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: None)


@pytest.fixture
def office():
    return Office.objects.create(
        code="BMX", name="Birmingham", boundary=SQUARE, is_selected=True, is_primary=True
    )


HERE = "here"


def make_report(location=HERE, **extra):
    if isinstance(location, str):
        location = Point(-86.81, 33.52, srid=4326)
    sender = User.objects.filter(username="sender").first() or User.objects.create_user("sender")
    fields = {
        "submitted_by": sender,
        "hazard": HazardType.objects.get(code="hail"),
        "magnitude": Decimal("1.75"),
        "location": location,
        "location_source": "device" if location else "",
        "observed_at": timezone.now() - timedelta(minutes=5),
        "reporter_callsign": "KD4PAT",
        "location_text": "Hwy 31 & Main",
        "moderation_status": "published",
    }
    fields.update(extra)
    return SpotterReport.objects.create(**fields)


def person(username, callsign, role=False):
    user = User.objects.create_user(
        username,
        f"{username}@example.org",
        "x",
        first_name=username.title(),
        last_name="Op",
        callsign=callsign,
        emergency_contact_name="Lee",
        emergency_contact_phone="+12055550000",
    )
    UserPhone.objects.create(user=user, number="+1205555" + str(1000 + user.pk)[-4:])
    policies.sync_policies()
    policies.record_acceptances(user, policies.current_documents(), None)
    if role:
        user.groups.add(Group.objects.get(name="net_control"))
    return user


def warning(office):
    alert = make_alert("Tornado Warning", f"W{Net.objects.count()}{timezone.now().timestamp()}")
    alert.office = office
    alert.save(update_fields=["office"])
    return alert


def start(user, office, **kw):
    return service.activate(user, "Test net", [office], **kw)


def kinds(net):
    return list(net.log.order_by("id").values_list("kind", flat=True))


# --- Who may start a net --------------------------------------------------------------


def test_seeds_exist():
    assert Group.objects.filter(name="net_control").exists()
    assert DispositionReason.objects.filter(code="other", note_required=True).exists()
    default = ChecklistTemplate.objects.get(organization__isnull=True)
    assert default.items.count() == 5  # station ID is its own button (0003)
    assert not default.items.filter(label__icontains="station identification").exists()


def test_anyone_may_start_while_a_warning_is_active(office, spotter):  # noqa: F811
    allowed, reason, _ = access.start_check(spotter)
    assert not allowed and "watch or warning" in reason
    alert = warning(office)
    allowed, _reason, under = access.start_check(spotter)
    assert allowed and under == alert


def test_warning_outside_selected_cwas_does_not_count(office, spotter):  # noqa: F811
    other = Office.objects.create(code="HUN", name="Huntsville")
    warning(other)
    assert not access.can_start(spotter)


def test_role_holder_may_start_any_time(office):
    ncs = person("ncs", "K4NCS", role=True)
    assert access.can_start(ncs)


def test_callsign_needed_for_radio_nets_not_chat(office):
    user = person("nocall", None, role=True)
    assert access.start_check(user)[0]  # a chat net needs no callsign
    assert "callsign" in access.why_not_ncs(user, "amateur")
    assert "GMRS callsign" in access.why_not_ncs(user, "gmrs")
    assert access.why_not_ncs(user, "chat") is None
    with pytest.raises(service.NetError, match="callsign"):
        service.activate(user, "Net", [office])
    net = service.activate(user, "Chat net", [office], service="chat")
    assert net.current_shift().callsign == "Nocall Op"


def test_start_rule_settings(office, spotter, admin_user):  # noqa: F811
    config.save(admin_user, start_rule="anyone")
    assert access.can_start(spotter)
    config.save(admin_user, start_rule="role")
    warning(office)
    assert not access.can_start(spotter)
    assert access.can_start(person("ncs", "K4NCS", role=True))


def test_one_open_net_per_organization(client, office):  # noqa: F811
    """Several nets can be open, one per organization (owner request 2026-12-10)."""
    first = person("one", "K4ONE", role=True)
    second = person("two", "K4TWO", role=True)
    one = start(first, office)
    assert access.can_start(second)  # in general: yes
    assert not access.start_check(second, organization=None)[0]
    with pytest.raises(service.NetError, match="no organization is already open by NCS K4ONE"):
        start(second, office)
    with pytest.raises(IntegrityError), transaction.atomic():
        Net.objects.create(name="x", activated_at=timezone.now(), activated_by=second)
    ares = Organization.objects.create(name="County ARES")
    two = start(second, office, organization=ares)
    assert {n.pk for n in access.open_nets()} == {one.pk, two.pk}
    with pytest.raises(service.NetError, match="County ARES's net is already open"):
        start(person("three", "K4TRE", role=True), office, organization=ares)
    # The top bar: a count, linking to the Nets page; the Nets page lists both.
    client.force_login(person("view", "KD4VEW"))
    status = client.get("/net/status/").json()
    assert len(status["nets"]) == 2 and status["net"] is None
    page = client.get("/").content.decode()
    assert '<span class="net-count">2</span>' in page and page.count("Net log · ") == 2
    client.force_login(second)  # may start one: sees the form
    index = client.get("/net/").content.decode()
    assert "Start another net" in index and "(its net is open)" in index
    # A report in both areas joins both nets.
    from apps.nets.attach import auto_attach

    report = make_report()
    auto_attach(report)
    assert {r.net_id for r in report.net_entries.all()} == {one.pk, two.pk}


# --- Activation, NCS, securing -----------------------------------------------------------


def test_activate_writes_log_shift_and_checklist(office, spotter):  # noqa: F811
    alert = warning(office)
    net = start(spotter, office, opened_under=alert)
    assert net.current_shift().callsign == "KD4PAT"
    assert kinds(net) == ["activated"]
    assert "Tornado Warning" in net.log.get().text
    assert net.tasks.count() == 5


def test_organization_checklist_used(office):
    org = Organization.objects.create(name="County ARES")
    own = ChecklistTemplate.objects.create(name="ARES", organization=org)
    own.items.create(label="Call the EOC")
    net = start(person("ncs", "K4NCS", role=True), office, organization=org)
    assert list(net.tasks.values_list("label", flat=True)) == ["Call the EOC"]


def test_take_over_and_secure(office, spotter):  # noqa: F811
    warning(office)
    net = start(spotter, office)
    ncs = person("ncs", "K4NCS", role=True)
    assert access.can_take_over(ncs, net) and not access.can_take_over(spotter, net)
    service.take_over(net, ncs)
    assert net.current_shift().user == ncs
    assert not access.is_ncs(spotter, net) and not access.can_operate(spotter, net)
    service.check_in(net, ncs, "kd4abc")
    service.secure(net, ncs)
    net.refresh_from_db()
    assert net.status == "secured" and net.current_shift() is None
    assert not net.stations.filter(checked_out_at__isnull=True).exists()
    assert kinds(net) == ["activated", "ncs_change", "check_in", "secured"]
    assert "1 station checked out" in net.log.first().text
    assert not access.can_operate(ncs, net)
    with pytest.raises(service.NetError):
        service.check_in(net, ncs, "KD4XYZ")


# --- Roster and log ----------------------------------------------------------------------


def test_roster(office):
    ncs = person("ncs", "K4NCS", role=True)
    member = person("abc", "KD4ABC")
    net = start(ncs, office)
    service.check_in(net, ncs, "kd4abc", "mobile", "Pelham")
    station = net.stations.get()
    assert station.user == member and station.name == "Abc Op" and station.status == "mobile"
    service.check_in(net, ncs, "KD4ABC", "standby")  # again: an update, not a second row
    assert net.stations.count() == 1 and net.stations.get().status == "standby"
    service.set_status(net, ncs, station.pk, "fixed")
    service.check_out(net, ncs, station.pk)
    with pytest.raises(service.NetError):
        service.check_out(net, ncs, station.pk)
    service.check_in(net, ncs, "KD4ABC")  # back in later: a new check-in
    assert net.stations.count() == 2
    assert kinds(net) == ["activated", "check_in", "status", "status", "check_out", "check_in"]
    with pytest.raises(service.NetError):
        service.check_in(net, ncs, "not a call!")


def test_notes_and_traffic(office):
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    service.add_note(net, ncs, "kd4abc", "Hail starting in Pelham")
    service.add_note(net, ncs, "", "Message for EMA", traffic=True)
    note, traffic = net.log.filter(kind__in=["note", "traffic"]).order_by("id")
    assert note.station_callsign == "KD4ABC" and traffic.kind == "traffic"
    with pytest.raises(service.NetError):
        service.add_note(net, ncs, "", "   ")


def test_checklist(office):
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    task = net.tasks.first()
    service.set_task(net, ncs, task.pk, True)
    assert service.set_task(net, ncs, task.pk, True) is None  # already done
    task.refresh_from_db()
    assert task.done_at and task.done_by == ncs
    assert net.log.first().text == f"✓ {task.label}"


def test_version_changes_with_every_action(office):
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    v = service.version(net)
    service.check_in(net, ncs, "KD4ABC")
    assert service.version(net) > v


# --- Report queue -------------------------------------------------------------------------


def test_reports_join_by_area_and_time(office):
    ncs = person("ncs", "K4NCS", role=True)
    before = make_report()  # sent an hour ago: not in a net started now...
    SpotterReport.objects.filter(pk=before.pk).update(
        created_at=timezone.now() - timedelta(hours=1)
    )
    recent = make_report()  # ...but one from minutes ago is brought in at activation
    net = start(ncs, office)
    assert list(net.queue.values_list("report_id", flat=True)) == [recent.pk]

    inside = make_report()
    outside = make_report(location=Point(-80, 40, srid=4326))
    nowhere = make_report(
        location=None,
        location_mode="landmark",
        location_landmark="Somewhere unfindable",
        location_city="Pelham",
        location_state="AL",
        geocode_status="not_found",
    )
    for r in (inside, outside, nowhere):
        attach.auto_attach(r)
    attach.auto_attach(inside)  # twice: still once
    ids = set(net.queue.values_list("report_id", flat=True))
    assert ids == {recent.pk, inside.pk, nowhere.pk}
    assert LogEntry.objects.filter(net=net, kind="report_received").count() == 3


def test_no_active_net_no_attach(office):
    assert attach.auto_attach(make_report()) is None


def test_geocoded_report_attached_after_geocoding(office, monkeypatch):
    from apps.reports import tasks as report_tasks
    from apps.slack import tasks as slack_tasks

    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    report = make_report(
        location=None,
        geocode_status="pending",
        location_mode="landmark",
        location_landmark="Oak Mountain State Park",
        location_city="Pelham",
        location_state="AL",
    )

    def found(r):
        r.location = Point(-86.5, 33.5, srid=4326)
        r.save(update_fields=["location"])
        return "found"

    monkeypatch.setattr("apps.reports.geocode.geocode_report", found)
    monkeypatch.setattr(slack_tasks.relay_spotter_report, "delay", lambda pk: None)
    report_tasks.geocode_then_relay(report.pk)
    assert net.queue.filter(report=report).exists()


def test_manual_add_and_disposition(office):
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    far = make_report(location=Point(-80, 40, srid=4326))
    row = service.attach_report(net, far, by=ncs, added="manual")
    assert row.added == "manual" and "added by net control" in net.log.first().text
    other = DispositionReason.objects.get(code="other")
    with pytest.raises(service.NetError, match="Add a note"):
        service.disposition(net, ncs, row.pk, "not_relayed", reason=other)
    with pytest.raises(service.NetError, match="why"):
        service.disposition(net, ncs, row.pk, "not_relayed")
    service.disposition(net, ncs, row.pk, "not_relayed", reason=other, note="Spotter unsure")
    row.refresh_from_db()
    assert row.state == "not_relayed" and row.reason == other
    assert "Not relayed (Other)" in net.log.first().text


def test_disposition_after_secured(office):
    ncs = person("ncs", "K4NCS", role=True)
    acting = person("act", "K4ACT")
    net = start(ncs, office)
    row = service.attach_report(net, make_report())
    service.secure(net, ncs)
    net.refresh_from_db()
    assert access.can_disposition(ncs, net)  # role holder and former NCS
    assert not access.can_disposition(acting, net)
    service.disposition(net, ncs, row.pk, "relayed")
    assert NetReport.objects.get(pk=row.pk).state == "relayed"


def test_constraints_back_up_the_rules(office):
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    row = service.attach_report(net, make_report())
    with pytest.raises(IntegrityError), transaction.atomic():
        NetReport.objects.filter(pk=row.pk).update(disposition="not_relayed")  # no reason
    with pytest.raises(IntegrityError), transaction.atomic():
        NetReport.objects.filter(pk=row.pk).update(disposition="rejected")  # no reason
    with pytest.raises(IntegrityError), transaction.atomic():
        Station.objects.create(net=net, callsign="bad call", checked_in_at=timezone.now())


def test_removed_account_leaves_net_log(office, admin_user):
    from apps.accounts import removal

    ncs = person("ncs", "K4NCS", role=True)
    member = person("abc", "KD4ABC")
    net = start(ncs, office)
    service.check_in(net, ncs, "KD4ABC")
    removal.remove_user(member, admin_user, "other", "delete")
    station = net.stations.get()
    assert station.user is None and station.name == "" and station.callsign == "KD4ABC"
    removal.remove_user(ncs, admin_user, "other", "delete")
    assert net.log.filter(station_callsign="K4NCS").exists()


# --- Check-in types, places and pins ----------------------------------------------------


def test_check_in_parses_several_and_keys(office):  # noqa: F811
    from apps.nets.service import parse_check_ins

    assert parse_check_ins("kd4abc, n4xyz ma; w4qrs f Pelham City Hall", "fixed", "ignored") == [
        ("kd4abc", "fixed", ""),
        ("n4xyz", "mobile_aprs", ""),
        ("w4qrs", "fixed", "Pelham City Hall"),
    ]
    assert parse_check_ins("kd4abc", "mobile_sn", "Hwy 31") == [("kd4abc", "mobile_sn", "Hwy 31")]
    with pytest.raises(service.NetError):
        parse_check_ins(" , ", "fixed")


def test_check_in_many_keeps_good_ones(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    with pytest.raises(service.NetError, match="Checked in KD4ABC"):
        service.check_in_many(net, ncs, "kd4abc, ?!", "fixed")
    assert list(net.stations.values_list("callsign", flat=True)) == ["KD4ABC"]


def test_telemetry_only_for_mobile(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    service.check_in(net, ncs, "KD4ABC", "mobile_aprs")
    station = net.stations.get()
    assert (station.status, station.telemetry, station.kind_label) == (
        "mobile",
        "aprs",
        "Mobile + APRS",
    )
    service.set_status(net, ncs, station.pk, "fixed")
    station.refresh_from_db()
    assert (station.status, station.telemetry) == ("fixed", "")
    with pytest.raises(service.NetError):
        service.check_in(net, ncs, "KD4ABC", "bogus")


def test_places_are_remembered_and_pins_win(
    office,  # noqa: F811
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    from apps.core import places
    from apps.core.models import Place
    from apps.nets import tasks
    from apps.reports import geocode

    calls = []
    monkeypatch.setattr(geocode.config, "geocoders", lambda: ["census"])
    monkeypatch.setitem(geocode.PROVIDERS, "census", lambda q: calls.append(q) or (33.30, -86.70))
    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: tasks.locate_station(pk))
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    with django_capture_on_commit_callbacks(execute=True):
        service.check_in(net, ncs, "KD4ABC", "fixed", "123 Main St., Pelham AL")
    assert len(calls) == 1
    assert Place.objects.get().key == "123 main st pelham al"
    service.check_in(net, ncs, "N4XYZ", "fixed", "123 main st pelham al")
    assert len(calls) == 1  # from core_place, no geocoder call
    station = net.stations.get(callsign="N4XYZ")
    assert station.location is not None and station.location_source == "geocoded"
    # A pin replaces the geocoder's guess for that text, and a geocoder never overwrites it.
    service.check_in(net, ncs, "W4QRS", "fixed", "123 Main St Pelham AL", lat="33.5", lon="-86.9")
    assert Place.objects.get().source == "pinned"
    places.remember("123 Main St Pelham AL", 1, 1)
    assert places.find("123 MAIN ST PELHAM AL") == (33.5, -86.9)


def test_fixed_station_reuses_last_location(office):  # noqa: F811
    from django.contrib.gis.geos import Point

    ncs = person("ncs", "K4NCS", role=True)
    first = start(ncs, office)
    service.check_in(first, ncs, "KD4ABC", "fixed", "Home QTH", lat="33.4", lon="-86.8")
    service.secure(first, ncs)
    second = start(ncs, office)
    service.check_in(second, ncs, "KD4ABC", "fixed")
    station = second.stations.get()
    assert station.location_source == "previous" and station.location_text == "Home QTH"
    assert station.location.equals_exact(Point(-86.8, 33.4, srid=4326), 1e-6)
    assert "last known location" in second.log.filter(kind="check_in").get().text
    service.check_in(second, ncs, "N4MOB", "mobile")
    assert second.stations.get(callsign="N4MOB").location is None


# --- Reject, undo and Slack ---------------------------------------------------------------


def test_reasons_seeded_for_each_disposition():
    codes = dict(DispositionReason.objects.values_list("code", "applies_to"))
    assert codes["no_time"] == codes["nws_unreachable"] == "not_relayed"
    for code in ["low_quality", "false_report", "safety", "spam", "reject_other"]:
        assert codes[code] == "rejected"


def test_reject_hides_and_undo_restores(office, django_capture_on_commit_callbacks, monkeypatch):  # noqa: F811
    from apps.reports import feed
    from apps.slack import tasks as slack_tasks

    refreshed, withdrawn, restored = [], [], []
    monkeypatch.setattr(slack_tasks.refresh_spotter_post, "delay", refreshed.append)
    monkeypatch.setattr(slack_tasks.withdraw_spotter_post, "delay", withdrawn.append)
    monkeypatch.setattr(slack_tasks.restore_spotter_post, "delay", restored.append)
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    report = make_report()
    row = service.attach_report(net, report)
    spam = DispositionReason.objects.get(code="spam")
    no_time = DispositionReason.objects.get(code="no_time")
    with pytest.raises(service.NetError, match="rejected"):
        service.disposition(net, ncs, row.pk, "rejected", reason=no_time)  # wrong list
    with django_capture_on_commit_callbacks(execute=True):
        service.disposition(net, ncs, row.pk, "rejected", reason=spam)
    report.refresh_from_db()
    assert report.rejected_at is not None and report.rejected_reason == "Spam"
    assert all(i["id"] != str(report.public_id) for i in feed.items())
    assert withdrawn == [report.pk] and refreshed == []  # rejecting deletes the Slack post
    with django_capture_on_commit_callbacks(execute=True):
        service.undo_disposition(net, ncs, row.pk)
    report.refresh_from_db()
    assert report.rejected_at is None and NetReport.objects.get(pk=row.pk).state == "new"
    assert any(i["id"] == str(report.public_id) for i in feed.items())
    assert restored == [report.pk] and refreshed == []  # undone: posted again
    # Not relayed doesn't touch Slack; relayed does, and shows in the feed.
    with django_capture_on_commit_callbacks(execute=True):
        service.disposition(net, ncs, row.pk, "not_relayed", reason=no_time)
    assert refreshed == []
    service.undo_disposition(net, ncs, row.pk)
    with django_capture_on_commit_callbacks(execute=True):
        service.disposition(net, ncs, row.pk, "relayed")
    assert refreshed == [report.pk]
    # Relayed, then rejected after all: deleted; changed back to relayed: posted again.
    with django_capture_on_commit_callbacks(execute=True):
        service.disposition(net, ncs, row.pk, "rejected", reason=spam)
        service.disposition(net, ncs, row.pk, "relayed")
    assert withdrawn == [report.pk, report.pk] and restored == [report.pk, report.pk]
    (item,) = [i for i in feed.items() if i["id"] == str(report.public_id)]
    assert item["relayed"] is True
