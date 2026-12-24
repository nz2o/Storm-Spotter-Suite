"""After-action report for one net (FR-18, FR-71): what ran, who checked in, the storm
reports and what became of them, traffic passed, the checklist and the full log.

One builder feeds the printable page (the main way out: print or save as PDF), a CSV of the
log and a plain-text version for e-mail. Visibility follows the net page: anyone who may view
nets sees it; injuries / fatalities only for those who may see them (reports.access).
Third parties' names and contacts are never included.
"""

import csv
import io
from collections import Counter
from zoneinfo import ZoneInfo

from django.utils import timezone

from .models import LogEntry, NetReport

K = LogEntry.Kind


def _duration(start, end):
    if not start or not end or end < start:
        return ""
    minutes = int((end - start).total_seconds() // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


def build(net, user):
    from apps.reports.access import can_see_casualties
    from apps.reports.config import user_time_zone
    from apps.reports.feed import spotter_item

    now = timezone.now()
    end = net.secured_at or now
    casualties_ok = can_see_casualties(user)

    shifts = list(net.shifts.select_related("user").order_by("started_at"))
    for s in shifts:
        s.duration = _duration(s.started_at, s.ended_at or end)

    stations = list(net.stations.select_related("user").order_by("checked_in_at", "pk"))
    for st in stations:
        st.duration = _duration(st.checked_in_at, st.checked_out_at or end)
    people = {(st.user_id or st.label.upper()) for st in stations}
    kinds = Counter(st.status for st in stations)

    rows = list(
        NetReport.objects.filter(net=net)
        .select_related("report__hazard", "reason", "disposition_by", "report__casualties")
        .prefetch_related("report__observations")
        .order_by("report__observed_at", "pk")
    )
    reports = []
    for row in rows:
        item = spotter_item(row.report)
        cas = getattr(row.report, "casualties", None) if casualties_ok else None
        reports.append({"row": row, "item": item, "casualties": cas})
    states = Counter(row.state for row in rows)

    log = list(net.log.select_related("created_by").order_by("at", "pk"))
    traffic = [e for e in log if e.kind == K.TRAFFIC]
    notes = [e for e in log if e.kind == K.NOTE]
    tasks = list(net.tasks.select_related("done_by").order_by("sort", "pk"))

    zone = user_time_zone(user)
    tz = ZoneInfo(zone)
    multi_day = net.activated_at.astimezone(tz).date() != end.astimezone(tz).date()
    return {
        "net": net,
        "zone": zone,
        # Times carry the date when the net crosses midnight (Django and strftime formats).
        "multi_day": multi_day,
        "t": "m-d H:i" if multi_day else "H:i",
        "ts": "m-d H:i:s" if multi_day else "H:i:s",
        "generated_at": now,
        "ended_at": net.secured_at,
        "duration": _duration(net.activated_at, end),
        "offices": [o.pk for o in net.offices.all()],
        "repeaters": list(net.repeaters.all()),
        "shifts": shifts,
        "stations": stations,
        "station_count": len(people),
        "online_count": sum(1 for st in stations if st.online),
        "kinds": [
            (label, kinds[code]) for code, label in net.stations.model.Status.choices if kinds[code]
        ],
        "reports": reports,
        "report_counts": {
            "total": len(rows),
            "relayed": states["relayed"],
            "not_relayed": states["not_relayed"],
            "rejected": states["rejected"],
            "new": states["new"],
        },
        "casualties_ok": casualties_ok,
        "traffic": traffic,
        "notes": notes,
        "tasks": tasks,
        "tasks_done": sum(1 for t in tasks if t.done_at),
        "log": log,
    }


def _fmt(value, zone, fmt="%Y-%m-%d %H:%M"):
    if not value:
        return ""
    return value.astimezone(zone).strftime(fmt)


def _who(user):
    if user is None:
        return ""
    return user.get_full_name() or user.username


def filename(net, ext):
    day = timezone.localtime(net.activated_at).strftime("%Y%m%d")
    slug = "".join(c if c.isalnum() else "-" for c in net.name.lower()).strip("-")[:40]
    return f"net-{net.pk}-{day}-{slug or 'report'}.{ext}"


def to_csv(data):
    """The full log, one line per entry, in the reader's time zone."""
    zone = ZoneInfo(data["zone"])
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["time", "zone", "kind", "station", "to", "text", "place", "report", "by"])
    from apps.reports.log import safe_cell  # text a spreadsheet would run as a formula

    for e in data["log"]:
        w.writerow(map(safe_cell, [
            _fmt(e.at, zone, "%Y-%m-%d %H:%M:%S"),
            _fmt(e.at, zone, "%Z"),
            e.get_kind_display(),
            e.station_callsign,
            e.to_station,
            e.text,
            e.location_text,
            e.report_id or "",
            _who(e.created_by),
        ]))  # fmt: skip
    return "﻿" + out.getvalue()  # BOM: Excel reads it as UTF-8


def to_text(data):
    """Plain text, to paste into an e-mail or a document."""
    net = data["net"]
    zone = ZoneInfo(data["zone"])
    when = lambda v, f="%Y-%m-%d %H:%M %Z": _fmt(v, zone, f)  # noqa: E731
    hm = "%m-%d %H:%M" if data["multi_day"] else "%H:%M"
    hms = "%m-%d %H:%M:%S" if data["multi_day"] else "%H:%M:%S"
    lines = [f"NET REPORT: {net.name}", ""]
    facts = [
        ("Status", net.get_status_display()),
        ("Organization", str(net.organization or "")),
        ("Type", str(net.net_type or "")),
        ("Service", net.get_service_display()),
        ("Frequency", net.frequency_label or ""),
        ("Offices", ", ".join(data["offices"])),
        ("Opened", when(net.activated_at)),
        ("Closed", when(net.secured_at) if net.secured_at else "still open"),
        ("Length", data["duration"]),
    ]
    lines += [f"{k}: {v}" for k, v in facts if v]
    if net.notes:
        lines += ["", "Notes:", net.notes]

    rc = data["report_counts"]
    lines += [
        "",
        "SUMMARY",
        f"Stations: {data['station_count']}"
        + (f" ({data['online_count']} online)" if data["online_count"] else ""),
        f"Storm reports: {rc['total']} (relayed to NWS {rc['relayed']}, not relayed "
        f"{rc['not_relayed']}, rejected {rc['rejected']}, not dispositioned {rc['new']})",
        f"Traffic: {len(data['traffic'])}  Notes: {len(data['notes'])}",
    ]
    if data["tasks"]:
        lines.append(f"Checklist: {data['tasks_done']} of {len(data['tasks'])} done")

    if data["shifts"]:
        lines += ["", "NET CONTROL"]
        for s in data["shifts"]:
            end = when(s.ended_at, hm) if s.ended_at else "end"
            lines.append(f"{when(s.started_at, hm)} to {end}  {s.callsign}  ({s.duration})")

    lines += ["", "STATIONS"]
    for st in data["stations"]:
        out = when(st.checked_out_at, hm) if st.checked_out_at else "still in"
        extra = " (online)" if st.online else ""
        place = f"  {st.location_text}" if st.location_text else ""
        lines.append(
            f"{when(st.checked_in_at, hm)} to {out}  {st.label}{extra}  {st.kind_label}{place}"
        )
    if not data["stations"]:
        lines.append("(none)")

    lines += ["", "STORM REPORTS"]
    for r in data["reports"]:
        item, row = r["item"], r["row"]
        what = ("TEST " if item["test"] else "") + item["label"]
        what += f" {item['magnitude']}" if item["magnitude"] else ""
        state = row.get_disposition_display() if row.disposition else "Not dispositioned"
        why = ""
        if row.reason:
            note = f": {row.disposition_note}" if row.disposition_note else ""
            why = f" ({row.reason.label}{note})"
        lines.append(
            f"{when(item['when'], hm)}  #{row.report_id} {what}  {item['place'] or ''}"
            f"  {item['callsign'] or ''}  -> {state}{why}"
        )
        if r["casualties"]:
            c = r["casualties"]
            lines.append(f"    Injuries {c.injuries}, fatalities {c.fatalities}")
    if not data["reports"]:
        lines.append("(none)")

    if data["traffic"]:
        lines += ["", "TRAFFIC"]
        for e in data["traffic"]:
            to = f" -> {e.to_station}" if e.to_station else ""
            lines.append(f"{when(e.at, hm)}  {e.station_callsign}{to}: {e.text}")

    if data["tasks"]:
        lines += ["", "CHECKLIST"]
        for t in data["tasks"]:
            mark = f"done {when(t.done_at, hm)}" if t.done_at else "not done"
            lines.append(f"[{'x' if t.done_at else ' '}] {t.label}  ({mark})")

    lines += ["", "LOG"]
    for e in data["log"]:
        who = f"{e.station_callsign}: " if e.station_callsign else ""
        to = f"-> {e.to_station}: " if e.to_station else ""
        lines.append(f"{when(e.at, hms)}  {e.get_kind_display()}  {who}{to}{e.text}")

    lines += ["", f"Generated {when(data['generated_at'])}"]
    return "\n".join(lines) + "\n"
