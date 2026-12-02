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
    assert default.items.count() == 6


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


def test_callsign_needed(office):
    user = person("nocall", None, role=True)
    allowed, reason, _ = access.start_check(user)
    assert not allowed and "callsign" in reason


def test_start_rule_settings(office, spotter, admin_user):  # noqa: F811
    config.save(admin_user, start_rule="anyone")
    assert access.can_start(spotter)
    config.save(admin_user, start_rule="role")
    warning(office)
    assert not access.can_start(spotter)
    assert access.can_start(person("ncs", "K4NCS", role=True))


def test_only_one_active_net(office):
    first = person("one", "K4ONE", role=True)
    second = person("two", "K4TWO", role=True)
    start(first, office)
    assert not access.can_start(second)
    with pytest.raises(service.NetError, match="just activated by NCS K4ONE"):
        start(second, office)
    with pytest.raises(IntegrityError), transaction.atomic():
        Net.objects.create(name="x", activated_at=timezone.now(), activated_by=second)


# --- Activation, NCS, securing -----------------------------------------------------------


def test_activate_writes_log_shift_and_checklist(office, spotter):  # noqa: F811
    alert = warning(office)
    net = start(spotter, office, opened_under=alert)
    assert net.current_shift().callsign == "KD4PAT"
    assert kinds(net) == ["activated"]
    assert "Tornado Warning" in net.log.get().text
    assert net.tasks.count() == 6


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
    with pytest.raises(service.NetError, match="Verify the report first"):
        service.disposition(net, ncs, row.pk, "relayed")
    service.verify(net, ncs, row.pk)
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
    service.verify(net, ncs, row.pk)
    service.disposition(net, ncs, row.pk, "relayed")
    assert NetReport.objects.get(pk=row.pk).state == "relayed"


def test_constraints_back_up_the_rules(office):
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    row = service.attach_report(net, make_report())
    with pytest.raises(IntegrityError), transaction.atomic():
        NetReport.objects.filter(pk=row.pk).update(disposition="relayed")  # not verified
    service.verify(net, ncs, row.pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        NetReport.objects.filter(pk=row.pk).update(disposition="not_relayed")  # no reason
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
