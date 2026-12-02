"""Every change to a net goes through here: one function per action, each in a
transaction, each writing its net log line (FR-53). Because every change writes a log
line, the newest log id is also the net's "version" the polling screen compares."""

import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from apps.accounts.models import User

from .models import (
    ChecklistTemplate,
    LogEntry,
    NcsShift,
    Net,
    NetReport,
    Station,
    Task,
)

CALLSIGN = re.compile(r"^[A-Z0-9/]{3,10}$")
ATTACH_RECENT = timedelta(minutes=30)
K = LogEntry.Kind


class NetError(Exception):
    """A request that can't be done; the message is shown to the person."""


def _log(net, kind, text="", callsign="", report=None, by=None, at=None):
    return LogEntry.objects.create(
        net=net,
        at=at or timezone.now(),
        kind=kind,
        station_callsign=callsign,
        text=text,
        report=report,
        created_by=by,
    )


def version(net):
    """Changes whenever anything on the net changes (see module docstring)."""
    return LogEntry.objects.filter(net=net).aggregate(v=Max("id"))["v"] or 0


def clean_callsign(value):
    call = (value or "").strip().upper()
    if not CALLSIGN.match(call):
        raise NetError("Enter a callsign: 3–10 letters and numbers (e.g. KD4ABC).")
    return call


def _locked(net):
    """Re-read the net with a row lock, so concurrent actions see each other."""
    return Net.objects.select_for_update().get(pk=net.pk)


def _require_active(net):
    if not net.is_active:
        raise NetError("This net has been secured.")


def checklist_for(organization):
    if organization is not None:
        own = ChecklistTemplate.objects.filter(organization=organization).first()
        if own is not None:
            return own
    return ChecklistTemplate.objects.filter(organization__isnull=True).first()


def activate(user, name, offices, repeaters=(), organization=None, notes="", opened_under=None):
    """Open a net with `user` as NCS. Only one net can be active: if someone else got there
    first, NetError says who."""
    now = timezone.now()
    name = (name or "").strip()
    if not name:
        raise NetError("Give the net a name.")
    if not offices:
        raise NetError("Choose at least one CWA for the net's area.")
    try:
        with transaction.atomic():
            net = Net.objects.create(
                name=name[:150],
                organization=organization,
                activated_at=now,
                activated_by=user,
                opened_under=opened_under,
                notes=notes,
                created_by=user,
                modified_by=user,
            )
    except IntegrityError:
        current = Net.objects.filter(status=Net.Status.ACTIVE).first()
        shift = current.current_shift() if current else None
        who = f" by NCS {shift.callsign}" if shift else ""
        raise NetError(f"A net was just activated{who}.") from None
    with transaction.atomic():
        net.offices.set(offices)
        net.repeaters.set(repeaters)
        NcsShift.objects.create(
            net=net, user=user, callsign=user.callsign, how="activated", started_at=now
        )
        template = checklist_for(organization)
        if template is not None:
            Task.objects.bulk_create(
                Task(net=net, label=item.label, sort=item.sort) for item in template.items.all()
            )
        text = f"Net activated. NCS {user.callsign}."
        if opened_under is not None:
            text += f" Opened under {opened_under.event_type.name}"
            if opened_under.warning_id:
                text += f" {opened_under.warning_id}"
            text += "."
        _log(net, K.ACTIVATED, text, user.callsign, by=user, at=now)
    from .attach import attach_recent

    attach_recent(net, since=now - ATTACH_RECENT)
    return net


def take_over(net, user):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        now = timezone.now()
        current = net.current_shift()
        if current and current.user_id == user.pk:
            raise NetError("You're already NCS.")
        if current:
            current.ended_at = now
            current.save(update_fields=["ended_at"])
        NcsShift.objects.create(
            net=net, user=user, callsign=user.callsign, how="took_over", started_at=now
        )
        was = f" from {current.callsign}" if current else ""
        return _log(
            net, K.NCS_CHANGE, f"{user.callsign} took over as NCS{was}.", user.callsign, by=user
        )


def secure(net, user):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        now = timezone.now()
        net.shifts.filter(ended_at__isnull=True).update(ended_at=now)
        still_in = net.stations.filter(checked_out_at__isnull=True)
        count = still_in.update(checked_out_at=now)
        net.status = Net.Status.SECURED
        net.secured_at = now
        net.secured_by = user
        net.modified_by = user
        net.save(update_fields=["status", "secured_at", "secured_by", "modified_by", "modified_at"])
        text = "Net secured."
        if count:
            text += f" {count} station{'s' if count != 1 else ''} checked out."
        return _log(net, K.SECURED, text, user.callsign or "", by=user, at=now)


def check_in(net, by, callsign, status="fixed", location_text="", name=""):
    """Check a station in; checking in a station that's already in updates it."""
    call = clean_callsign(callsign)
    if status not in Station.Status.values:
        raise NetError("Choose Mobile, Fixed or Standby.")
    location_text = (location_text or "").strip()[:200]
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = net.stations.filter(callsign=call, checked_out_at__isnull=True).first()
        label = Station.Status(status).label
        if station is not None:
            station.status = status
            if location_text and location_text != station.location_text:
                station.location_text = location_text
                station.location = None
            station.save(update_fields=["status", "location_text", "location"])
            entry = _log(net, K.STATUS, _station_text(label, location_text), call, by=by)
        else:
            person = User.objects.filter(callsign__iexact=call, is_active=True).first()
            station = Station.objects.create(
                net=net,
                callsign=call,
                user=person,
                name=(name or "").strip()[:150] or (person.get_full_name() if person else ""),
                status=status,
                location_text=location_text,
                checked_in_at=timezone.now(),
                created_by=by,
            )
            entry = _log(net, K.CHECK_IN, _station_text(label, location_text), call, by=by)
    if location_text and station.location is None:
        from .tasks import locate_station

        transaction.on_commit(lambda: locate_station.delay(station.pk))
    return entry


def _station_text(label, location_text):
    return label + (f" · {location_text}" if location_text else "")


def _open_station(net, station_id):
    station = net.stations.filter(pk=station_id, checked_out_at__isnull=True).first()
    if station is None:
        raise NetError("That station isn't checked in.")
    return station


def check_out(net, by, station_id):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id)
        station.checked_out_at = timezone.now()
        station.save(update_fields=["checked_out_at"])
        return _log(net, K.CHECK_OUT, "", station.callsign, by=by, at=station.checked_out_at)


def set_status(net, by, station_id, status):
    if status not in Station.Status.values:
        raise NetError("Choose Mobile, Fixed or Standby.")
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        station = _open_station(net, station_id)
        if station.status == status:
            return None
        station.status = status
        station.save(update_fields=["status"])
        return _log(net, K.STATUS, Station.Status(status).label, station.callsign, by=by)


def add_note(net, by, callsign, text, traffic=False):
    """A net log line: station callsign (optional) plus free text (FR-129)."""
    text = (text or "").strip()
    if not text:
        raise NetError("Type something to log.")
    call = clean_callsign(callsign) if (callsign or "").strip() else ""
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        return _log(net, K.TRAFFIC if traffic else K.NOTE, text[:2000], call, by=by)


def report_text(report):
    from apps.reports.feed import spotter_item

    item = spotter_item(report)
    text = item["label"]
    if item["magnitude"]:
        text += f" {item['magnitude']}"
    if item["place"]:
        text += f" — {item['place']}"
    if item["test"]:
        text = "TEST · " + text
    return text


def attach_report(net, report, by=None, added="auto"):
    """Put a report in the net's queue (once). Returns the queue row, or None if it was
    already there."""
    with transaction.atomic():
        try:
            with transaction.atomic():
                row = NetReport.objects.create(
                    net=net, report=report, added=added, added_at=timezone.now(), added_by=by
                )
        except IntegrityError:
            return None
        how = " (added by net control)" if added == "manual" else ""
        _log(
            net,
            K.REPORT_RECEIVED,
            report_text(report) + how,
            report.reporter_callsign,
            report=report,
            by=by,
        )
        return row


def _queue_row(net, row_id):
    row = (
        NetReport.objects.select_for_update()
        .select_related("report")
        .filter(net=net, pk=row_id)
        .first()
    )
    if row is None:
        raise NetError("That report isn't in this net's queue.")
    return row


def verify(net, by, row_id):
    with transaction.atomic():
        row = _queue_row(net, row_id)
        if row.verified_at:
            raise NetError("Already verified.")
        row.verified_at = timezone.now()
        row.verified_by = by
        row.save(update_fields=["verified_at", "verified_by"])
        return _log(
            net,
            K.REPORT_VERIFIED,
            "Verified: " + report_text(row.report),
            row.report.reporter_callsign,
            report=row.report,
            by=by,
        )


def disposition(net, by, row_id, value, reason=None, note=""):
    """Relayed to NWS, or not relayed with a reason (FR-67). Allowed after the net is
    secured, too."""
    note = (note or "").strip()[:500]
    if value not in ("relayed", "not_relayed"):
        raise NetError("Choose Relayed to NWS or Not relayed.")
    if value == "not_relayed":
        if reason is None or not reason.is_active:
            raise NetError("Choose why it wasn't relayed.")
        if reason.note_required and not note:
            raise NetError(f"Add a note for “{reason.label}”.")
    else:
        reason = None
    with transaction.atomic():
        row = _queue_row(net, row_id)
        if not row.verified_at:
            raise NetError("Verify the report first.")
        row.disposition = value
        row.reason = reason
        row.disposition_note = note
        row.disposition_at = timezone.now()
        row.disposition_by = by
        row.save(
            update_fields=[
                "disposition",
                "reason",
                "disposition_note",
                "disposition_at",
                "disposition_by",
            ]
        )
        label = "Relayed to NWS" if value == "relayed" else f"Not relayed ({reason.label})"
        text = f"{label}: {report_text(row.report)}"
        if note:
            text += f". {note}"
        return _log(
            net,
            K.REPORT_DISPOSITION,
            text,
            row.report.reporter_callsign,
            report=row.report,
            by=by,
        )


def set_task(net, by, task_id, done):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        task = net.tasks.filter(pk=task_id).first()
        if task is None:
            raise NetError("No such checklist item.")
        if bool(task.done_at) == bool(done):
            return None
        task.done_at = timezone.now() if done else None
        task.done_by = by if done else None
        task.save(update_fields=["done_at", "done_by"])
        text = f"✓ {task.label}" if done else f"Unticked: {task.label}"
        return _log(net, K.CHECKLIST, text, by.callsign or "", by=by)
