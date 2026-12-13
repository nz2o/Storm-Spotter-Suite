"""User activity report (FR-69): per person, over a date range.

- Storm reports they sent (TEST reports left out), and what became of them: relayed to NWS,
  not relayed, or rejected (hidden as false / low quality / ..., FR-68). Relay rate: relayed out of
  those net control decided on (relayed + not relayed). Rejected rate: rejected out of all
  they sent (the "flag rate": rejecting is how a report is flagged, FR-68).
- Nets: how many they checked into, and hours as NCS.
- Sign-ins: how many, the last one, last seen (FR-63, FR-64), and signed-in time. The sign-in
  log has sign-outs, but a session that just expires leaves none, so signed-in time adds up
  only sessions they signed out of; "days active" (a day with a sign-in, report, check-in
  or NCS shift) is the steadier measure.

Only people with any activity in the range are listed. Read-only.
"""

import csv
import io
from collections import defaultdict
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.accounts.models import LoginEvent
from apps.nets.models import NcsShift, NetReport, Station
from apps.reports.log import safe_cell
from apps.reports.models import SpotterReport

SESSION_CAP = timedelta(hours=24)  # a sign-in..sign-out longer than this isn't counted


def _hours(delta):
    return round(delta.total_seconds() / 3600, 1)


def _rate(part, whole):
    return round(100 * part / whole) if whole else None


def rows(period, now=None):
    """One dict per person active in the period, most reports first."""
    now = now or timezone.now()
    people = defaultdict(
        lambda: {"sent": 0, "relayed": 0, "not_relayed": 0, "rejected": 0, "nets": set(),
                 "ncs": timedelta(), "logins": 0, "signed_in": timedelta(), "days": set()}
    )  # fmt: skip
    local = lambda when: when.astimezone(period.tz).date()  # noqa: E731

    dispositions = NetReport.objects.filter(report=OuterRef("pk"))
    reports = (
        SpotterReport.objects.filter(
            submitted_by__isnull=False,
            is_test=False,
            created_at__gte=period.start,
            created_at__lt=period.end,
        )
        .annotate(
            relayed=Exists(dispositions.filter(disposition="relayed")),
            not_relayed=Exists(dispositions.filter(disposition="not_relayed")),
            net_rejected=Exists(dispositions.filter(disposition="rejected")),
        )
        .values("submitted_by_id", "created_at", "rejected_at", "relayed", "not_relayed",
                "net_rejected")
    )  # fmt: skip
    for r in reports:
        p = people[r["submitted_by_id"]]
        p["sent"] += 1
        p["days"].add(local(r["created_at"]))
        if r["rejected_at"] or r["net_rejected"]:
            p["rejected"] += 1
        elif r["relayed"]:
            p["relayed"] += 1
        elif r["not_relayed"]:
            p["not_relayed"] += 1

    for s in Station.objects.filter(
        user__isnull=False, checked_in_at__gte=period.start, checked_in_at__lt=period.end
    ).values("user_id", "net_id", "checked_in_at"):
        p = people[s["user_id"]]
        p["nets"].add(s["net_id"])
        p["days"].add(local(s["checked_in_at"]))

    for shift in NcsShift.objects.filter(
        user__isnull=False, started_at__gte=period.start, started_at__lt=period.end
    ).select_related("net"):
        end = shift.ended_at or shift.net.secured_at or now
        p = people[shift.user_id]
        p["ncs"] += max(end - shift.started_at, timedelta())
        p["days"].add(local(shift.started_at))

    events = LoginEvent.objects.filter(
        user__isnull=False,
        event_type__in=["login", "logout"],
        occurred_at__gte=period.start,
        occurred_at__lt=period.end + SESSION_CAP,
    ).order_by("user_id", "occurred_at")
    opened = {}
    for e in events.values("user_id", "event_type", "occurred_at"):
        uid, at = e["user_id"], e["occurred_at"]
        if e["event_type"] == "login":
            if at < period.end:
                people[uid]["logins"] += 1
                people[uid]["days"].add(local(at))
                opened[uid] = at
            else:
                opened.pop(uid, None)
        elif uid in opened:
            length = at - opened.pop(uid)
            if length <= SESSION_CAP:
                people[uid]["signed_in"] += length

    users = get_user_model().objects.in_bulk(list(people))
    last_logins = dict(
        LoginEvent.objects.filter(user_id__in=list(people), event_type="login")
        .order_by("user_id", "-occurred_at")
        .distinct("user_id")
        .values_list("user_id", "occurred_at")
    )
    out = []
    for uid, p in people.items():
        user = users.get(uid)
        if user is None:
            continue
        decided = p["relayed"] + p["not_relayed"]
        out.append(
            {
                "user": user,
                "name": user.get_full_name() or user.username,
                "callsign": user.callsign or user.gmrs_callsign or "",
                "sent": p["sent"],
                "relayed": p["relayed"],
                "not_relayed": p["not_relayed"],
                "rejected": p["rejected"],
                "relay_rate": _rate(p["relayed"], decided),
                "rejected_rate": _rate(p["rejected"], p["sent"]),
                "nets": len(p["nets"]),
                "ncs_hours": _hours(p["ncs"]),
                "logins": p["logins"],
                "signed_in_hours": _hours(p["signed_in"]),
                "days_active": len(p["days"]),
                "last_login": last_logins.get(uid),
                "last_seen": user.last_seen_at,
            }
        )
    out.sort(key=lambda r: (-r["sent"], -r["days_active"], r["name"].lower()))
    return out


def totals(rows_):
    keys = ("sent", "relayed", "not_relayed", "rejected", "nets_checkins", "logins")
    out = dict.fromkeys(keys, 0)
    for r in rows_:
        for key in ("sent", "relayed", "not_relayed", "rejected", "logins"):
            out[key] += r[key]
        out["nets_checkins"] += r["nets"]
    out["people"] = len(rows_)
    out["ncs_hours"] = round(sum(r["ncs_hours"] for r in rows_), 1)
    out["relay_rate"] = _rate(out["relayed"], out["relayed"] + out["not_relayed"])
    out["rejected_rate"] = _rate(out["rejected"], out["sent"])
    return out


CSV_FIELDS = [
    ("name", "Name"),
    ("callsign", "Callsign"),
    ("sent", "Reports sent"),
    ("relayed", "Relayed to NWS"),
    ("not_relayed", "Not relayed"),
    ("rejected", "Rejected"),
    ("relay_rate", "Relay rate %"),
    ("rejected_rate", "Rejected rate %"),
    ("nets", "Nets checked into"),
    ("ncs_hours", "NCS hours"),
    ("logins", "Sign-ins"),
    ("signed_in_hours", "Signed-in hours (sessions signed out of)"),
    ("days_active", "Days active"),
    ("last_login", "Last sign-in"),
    ("last_seen", "Last seen"),
]


def to_csv(rows_, period):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in CSV_FIELDS])
    for r in rows_:
        cells = []
        for key, _ in CSV_FIELDS:
            value = r[key]
            if key in ("last_login", "last_seen"):
                value = period.local(value)
            cells.append(safe_cell(value))
        writer.writerow(cells)
    return out.getvalue()
