"""Scheduled nets (owner request 2026-12-08): when each schedule's nets fall, opening them
on standby at the start time when the schedule says so, and Slack reminders.

Occurrences are computed in the schedule's own time zone from its start date and wall-clock
time: daily; weekly on chosen weekdays; monthly on the same date (the month's last day when
it's shorter); or monthly on the nth (or last) weekday.
"""

import calendar
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from .models import Net, NetSchedule

logger = logging.getLogger(__name__)
R = NetSchedule.Recurrence
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ORDINALS = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", -1: "last"}
LATE_START = timedelta(minutes=30)  # auto-open a net up to this late (e.g. after a restart)


def _zone(schedule):
    try:
        return ZoneInfo(schedule.time_zone)
    except Exception:  # noqa: BLE001
        return ZoneInfo("America/Chicago")


def week_of_month(day):
    """The nth weekday it is (1–5)."""
    return (day.day - 1) // 7 + 1


def _nth_weekday(year, month, weekday, n):
    days = [
        d for d in range(1, calendar.monthrange(year, month)[1] + 1)
        if date(year, month, d).weekday() == weekday
    ]  # fmt: skip
    if n == -1:
        return date(year, month, days[-1])
    return date(year, month, days[n - 1]) if n <= len(days) else None


def _dates(schedule, first, last):
    """The schedule's dates between first and last (inclusive)."""
    start = schedule.start_date
    end = min(last, schedule.ends_on) if schedule.ends_on else last
    if schedule.recurrence == R.NONE:
        if first <= start <= end:
            yield start
        return
    day = max(first, start)
    if schedule.recurrence in (R.DAILY, R.WEEKLY):
        days = set(schedule.weekdays or [start.weekday()])
        while day <= end:
            if schedule.recurrence == R.DAILY or day.weekday() in days:
                yield day
            day += timedelta(days=1)
        return
    year, month = day.year, day.month
    while date(year, month, 1) <= end:
        if schedule.recurrence == R.MONTHLY_DATE:
            last_day = calendar.monthrange(year, month)[1]
            hit = date(year, month, min(start.day, last_day))
        else:
            n = schedule.month_week or min(week_of_month(start), 4)
            hit = _nth_weekday(year, month, start.weekday(), n)
        if hit and max(first, start) <= hit <= end:
            yield hit
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def occurrences(schedule, after, before):
    """Aware start datetimes in [after, before)."""
    zone = _zone(schedule)
    first = after.astimezone(zone).date() - timedelta(days=1)
    last = before.astimezone(zone).date() + timedelta(days=1)
    out = []
    for day in _dates(schedule, first, last):
        at = datetime.combine(day, schedule.start_time, tzinfo=zone)
        if after <= at < before:
            out.append(at)
    return out


def next_occurrence(schedule, now=None):
    """The next start (or the one running now), or None."""
    now = now or timezone.now()
    since = now - timedelta(minutes=schedule.duration_minutes)
    found = occurrences(schedule, since, now + timedelta(days=400))
    return found[0] if found else None


def describe(schedule):
    """ "Tuesdays and Thursdays at 19:30 CST" style summary."""
    zone = _zone(schedule)
    when = datetime.combine(schedule.start_date, schedule.start_time, tzinfo=zone)
    at = f"at {schedule.start_time:%H:%M} {when.tzname()}"
    start = schedule.start_date
    if schedule.recurrence == R.NONE:
        return f"{start:%a %Y-%m-%d} {at}"
    if schedule.recurrence == R.DAILY:
        text = f"Daily {at}"
    elif schedule.recurrence == R.WEEKLY:
        names = [WEEKDAYS[d] + "s" for d in sorted(schedule.weekdays or [start.weekday()])]
        text = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
        text += f" {at}"
    elif schedule.recurrence == R.MONTHLY_DATE:
        text = f"Monthly on day {start.day} {at}"
    else:
        n = schedule.month_week or min(week_of_month(start), 4)
        text = f"The {ORDINALS[n]} {WEEKDAYS[start.weekday()]} of each month {at}"
    if schedule.ends_on:
        text += f", until {schedule.ends_on:%Y-%m-%d}"
    return text


def upcoming(now=None, days=7, limit=10):
    """[(when, schedule)] starting within `days` (or running now), soonest first."""
    now = now or timezone.now()
    rows = []
    opened = list(
        Net.objects.filter(
            schedule__isnull=False, activated_at__gte=now - timedelta(days=2)
        ).values_list("schedule_id", "activated_at")
    )
    for schedule in NetSchedule.objects.filter(is_active=True).select_related("net_type", "ncs"):
        length = timedelta(minutes=schedule.duration_minutes)
        for at in occurrences(schedule, now - length, now + timedelta(days=days)):
            # Already opened for this time (from an hour before until it would end): done.
            if any(sid == schedule.pk and at - timedelta(hours=1) <= when < at + length
                   for sid, when in opened):  # fmt: skip
                continue
            rows.append((at, schedule))
    rows.sort(key=lambda r: (r[0], r[1].name))
    return rows[:limit]


def cancel_occurrence(schedule, at, cancel=True):
    """Cancel one occurrence ahead (it won't open, and no reminder goes), or restore it.
    Returns True when it changed."""
    have = [t for t in schedule.cancelled_for if t >= timezone.now() - timedelta(days=2)]
    if cancel and at not in have:
        have.append(at)
    elif not cancel and at in have:
        have.remove(at)
    else:
        return False
    schedule.cancelled_for = sorted(have)
    schedule.save(update_fields=["cancelled_for", "modified_at"])
    return True


# --- the minute job ----------------------------------------------------------------------


def run(now=None):
    """Open scheduled nets that came due (waiting for an NCS, or on standby with the planned
    NCS), secure ones no one took NCS of by their end, and send due reminders. Returns
    what it did."""
    now = now or timezone.now()
    done = []
    from . import notify, service

    for net in Net.objects.filter(status=Net.Status.WAITING, schedule__isnull=False):
        end = net.activated_at + timedelta(minutes=net.schedule.duration_minutes)
        if end <= now:
            service.secure_unclaimed(net)
            notify.queue(net, "cancelled")
            done.append(("secured", net.schedule_id, net))
    for schedule in NetSchedule.objects.filter(is_active=True):
        for at in occurrences(schedule, now - LATE_START, now + timedelta(seconds=1)):
            if at in schedule.cancelled_for:
                continue
            if schedule.at_start != NetSchedule.AtStart.LIST and schedule.last_opened_for != at:
                done.append(("opened", schedule.pk, _open(schedule, at)))
        if schedule.remind_minutes and schedule.remind_stream_id:
            ahead = timedelta(minutes=schedule.remind_minutes)
            for at in occurrences(
                schedule, now + ahead - LATE_START, now + ahead + timedelta(seconds=1)
            ):
                if schedule.last_reminded_for != at and at not in schedule.cancelled_for:
                    done.append(("reminded", schedule.pk, _remind(schedule, at)))
    return done


def _mark(schedule, error="", **fields):
    for name, value in fields.items():
        setattr(schedule, name, value)
    schedule.last_error = error[:300]
    schedule.save(update_fields=[*fields, "last_error"])


def _open(schedule, at):
    """Open the scheduled net: on standby with the planned NCS when the schedule says so and
    they can operate it, else waiting for an NCS. Returns the net or None."""
    from . import service

    if Net.objects.filter(status__in=Net.OPEN, organization_id=schedule.organization_id).exists():
        _mark(schedule, "Another net of the same organization was open at the start time.",
              last_opened_for=at)  # fmt: skip
        return None
    note = ""
    if schedule.at_start == NetSchedule.AtStart.STANDBY:
        if schedule.ncs is None:
            note = "No planned NCS: opened waiting for an NCS."
        else:
            try:
                net = service.activate(
                    schedule.ncs, schedule.name, list(schedule.offices.all()),
                    repeaters=list(schedule.repeaters.all()),
                    organization=schedule.organization, notes=schedule.notes,
                    service=schedule.service, net_type=schedule.net_type,
                    acting_as=schedule.ncs_callsign, standby=True, schedule=schedule,
                )  # fmt: skip
                _mark(schedule, last_opened_for=at)
                return net
            except service.NetError as exc:
                note = f"{exc} Opened waiting for an NCS."
    try:
        net = service.open_waiting(schedule)
    except service.NetError as exc:
        _mark(schedule, str(exc), last_opened_for=at)
        return None
    _mark(schedule, note, last_opened_for=at)
    return net


def _remind(schedule, at):
    from . import notify

    zone = _zone(schedule)
    local = at.astimezone(zone)
    ncs = schedule.ncs_callsign or (schedule.ncs.callsign if schedule.ncs else "") or ""
    text = (
        f":radio: *{schedule.name}* ({schedule.net_type}, {schedule.get_service_display()}) "
        f"starts at {local:%H:%M %Z} ({schedule.remind_minutes} min)"
        + (f" · NCS {ncs}" if ncs else "")
        + f"\n<{notify.join_url(schedule)}|Join the net>"
    )
    try:
        notify.post(schedule.remind_stream, text)
    except Exception as exc:  # noqa: BLE001  a failed reminder mustn't stop the job
        logger.warning("Net reminder for schedule %s failed: %s", schedule.pk, exc)
        _mark(schedule, f"Reminder failed: {exc}", last_reminded_for=at)
        return False
    _mark(schedule, last_reminded_for=at)
    return True
