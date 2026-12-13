"""Net report (FR-70): the nets activated in a date range, one row each, with totals and the
repeaters used.

Per net: when, how long (activated to secured, or until now while open), its organization,
type and service, who was NCS, check-ins and unique stations, the repeaters it used (the ones
chosen when it was opened, and any it was moved to), and its storm reports with what net
control did with them. Cancelled nets (never run) are counted but not listed. Read-only.
"""

import csv
import io
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.nets.models import Net, Repeater
from apps.reports.log import safe_cell


def _hours(delta):
    return round(max(delta, timedelta()).total_seconds() / 3600, 1)


def rows(period, now=None):
    now = now or timezone.now()
    nets = (
        Net.objects.filter(activated_at__gte=period.start, activated_at__lt=period.end)
        .exclude(status=Net.Status.CANCELLED)
        .select_related("organization", "net_type", "frequency_repeater")
        .prefetch_related("repeaters", "shifts", "stations")
        .annotate(
            reports=Count("queue", distinct=True),
            relayed=Count("queue", filter=Q(queue__disposition="relayed"), distinct=True),
            not_relayed=Count("queue", filter=Q(queue__disposition="not_relayed"), distinct=True),
            rejected=Count("queue", filter=Q(queue__disposition="rejected"), distinct=True),
        )
        .order_by("activated_at")
    )
    out = []
    for net in nets:
        end = net.secured_at or now
        stations = list(net.stations.all())
        repeaters = {r.pk: r for r in net.repeaters.all()}
        if net.frequency_repeater_id and net.frequency_repeater_id not in repeaters:
            repeaters[net.frequency_repeater_id] = net.frequency_repeater
        ncs = []
        for shift in sorted(net.shifts.all(), key=lambda s: s.started_at):
            if shift.callsign not in ncs:
                ncs.append(shift.callsign)
        out.append(
            {
                "net": net,
                "name": net.name,
                "started": net.activated_at,
                "ended": net.secured_at,
                "open": net.secured_at is None,
                "hours": _hours(end - net.activated_at),
                "organization": str(net.organization or ""),
                "type": str(net.net_type or ""),
                "service": net.get_service_display(),
                "ncs": ncs,
                "checkins": len(stations),
                "stations": len({(s.callsign or s.name).upper() for s in stations}),
                "repeaters": sorted(repeaters.values(), key=lambda r: r.callsign),
                "reports": net.reports,
                "relayed": net.relayed,
                "not_relayed": net.not_relayed,
                "rejected": net.rejected,
            }
        )
    return out


def summary(rows_, period):
    """Totals for the period, and each repeater's use (nets and hours on it)."""
    cancelled = Net.objects.filter(
        activated_at__gte=period.start, activated_at__lt=period.end, status=Net.Status.CANCELLED
    ).count()
    stations = set()
    use = defaultdict(lambda: {"nets": 0, "hours": 0.0})
    for r in rows_:
        stations.update((s.callsign or s.name).upper() for s in r["net"].stations.all())
        for rpt in r["repeaters"]:
            use[rpt.pk]["nets"] += 1
            use[rpt.pk]["hours"] += r["hours"]
    found = Repeater.objects.in_bulk(list(use))
    repeaters = sorted(
        ({"repeater": found[pk], "nets": u["nets"], "hours": round(u["hours"], 1)}
         for pk, u in use.items() if pk in found),
        key=lambda x: (-x["nets"], x["repeater"].callsign),
    )  # fmt: skip
    return {
        "nets": len(rows_),
        "cancelled": cancelled,
        "hours": round(sum(r["hours"] for r in rows_), 1),
        "checkins": sum(r["checkins"] for r in rows_),
        "stations": len(stations),
        "reports": sum(r["reports"] for r in rows_),
        "relayed": sum(r["relayed"] for r in rows_),
        "repeaters": repeaters,
    }


CSV_FIELDS = [
    ("name", "Net"),
    ("started", "Started"),
    ("ended", "Secured"),
    ("hours", "Hours"),
    ("organization", "Organization"),
    ("type", "Type"),
    ("service", "Service"),
    ("ncs", "NCS"),
    ("checkins", "Check-ins"),
    ("stations", "Unique stations"),
    ("repeaters", "Repeaters"),
    ("reports", "Storm reports"),
    ("relayed", "Relayed to NWS"),
    ("not_relayed", "Not relayed"),
    ("rejected", "Rejected"),
]


def to_csv(rows_, period):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in CSV_FIELDS])
    for r in rows_:
        cells = []
        for key, _ in CSV_FIELDS:
            value = r[key]
            if key in ("started", "ended"):
                value = period.local(value) if value else "open"
            elif key == "ncs":
                value = ", ".join(value)
            elif key == "repeaters":
                value = ", ".join(f"{x.callsign} {x.frequency_mhz:.4f}" for x in value)
            cells.append(safe_cell(value))
        writer.writerow(cells)
    return out.getvalue()
