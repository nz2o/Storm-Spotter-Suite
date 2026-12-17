"""Report quality and moderation report (FR-73): the queues now, how fast they were worked
in a date range, and why reports were rejected or flagged.

Three things a report can go through:
- moderation: anonymous reports wait for a moderator to approve or reject them (FR-47);
- rejection: net control or a moderator rejects a report with a reason (FR-68; the
  reason list is edited by administrators), which hides it;
- Code of Conduct flags: anyone flags a report, and a moderator hides it or dismisses the
  flag (FR-106, FR-107).
"""

import csv
import io
from collections import Counter, defaultdict

from django.utils import timezone

from apps.reports.log import safe_cell
from apps.reports.models import ContentFlag, SpotterReport
from apps.reports.moderation import HIDDEN_PREFIX

from .relay import timing


def _minutes(start, end):
    if start is None or end is None:
        return None
    return max(0, round((end - start).total_seconds() / 60))


def category(reason):
    """The reason's category: the chosen reason without the note after ":"; a Code of
    Conduct hide keeps its reason ("Code of Conduct: Harassment ...")."""
    reason = (reason or "").strip()
    if reason.startswith(HIDDEN_PREFIX):
        return reason
    return reason.split(":", 1)[0].strip() or "No reason given"


def queue(now=None):
    """What's waiting right now, and since when."""
    now = now or timezone.now()
    pending = SpotterReport.objects.filter(moderation_status=SpotterReport.Moderation.PENDING)
    oldest_report = pending.order_by("created_at").values_list("created_at", flat=True).first()
    flags = ContentFlag.objects.filter(outcome=ContentFlag.Outcome.OPEN)
    oldest_flag = flags.order_by("flagged_at").values_list("flagged_at", flat=True).first()
    return {
        "pending": pending.count(),
        "pending_oldest": oldest_report,
        "pending_hours": round((now - oldest_report).total_seconds() / 3600, 1)
        if oldest_report else None,
        "flags": flags.values("report").distinct().count(),
        "flags_oldest": oldest_flag,
        "flags_hours": round((now - oldest_flag).total_seconds() / 3600, 1)
        if oldest_flag else None,
    }  # fmt: skip


def rows(period):
    """One row per moderation decision, rejection and flag in the range, oldest first."""
    out = []
    moderated = SpotterReport.objects.filter(
        moderated_at__gte=period.start,
        moderated_at__lt=period.end,
        moderation_status__in=["approved", "rejected"],
    ).select_related("hazard")
    for r in moderated:
        out.append({
            "kind": "moderation", "report": r.pk, "at": r.created_at, "decided": r.moderated_at,
            "minutes": _minutes(r.created_at, r.moderated_at), "outcome": r.moderation_status,
            "category": "", "hazard": r.hazard.label,
        })  # fmt: skip
    rejected = (
        SpotterReport.objects.filter(rejected_at__gte=period.start, rejected_at__lt=period.end)
        .exclude(is_test=True)
        .select_related("hazard")
    )
    for r in rejected:
        out.append({
            "kind": "rejection", "report": r.pk, "at": r.created_at, "decided": r.rejected_at,
            "minutes": _minutes(r.created_at, r.rejected_at), "outcome": "rejected",
            "category": category(r.rejected_reason), "hazard": r.hazard.label,
        })  # fmt: skip
    flags = ContentFlag.objects.filter(
        flagged_at__gte=period.start, flagged_at__lt=period.end
    ).select_related("report__hazard")
    for f in flags:
        out.append({
            "kind": "flag", "report": f.report_id, "at": f.flagged_at, "decided": f.decided_at,
            "minutes": _minutes(f.flagged_at, f.decided_at),
            "outcome": f.outcome or "open", "category": f.get_reason_display(),
            "hazard": f.report.hazard.label,
        })  # fmt: skip
    out.sort(key=lambda r: (r["decided"] or r["at"], r["kind"], r["report"]))
    return out


def summary(rows_, period):
    moderation = [r for r in rows_ if r["kind"] == "moderation"]
    submitted = SpotterReport.objects.filter(
        created_at__gte=period.start,
        created_at__lt=period.end,
        moderation_status__in=["pending", "approved", "rejected"],
    ).count()
    rejections = [r for r in rows_ if r["kind"] == "rejection"]
    flags = [r for r in rows_ if r["kind"] == "flag"]
    by_reason = defaultdict(Counter)
    for f in flags:
        by_reason[f["category"]][f["outcome"]] += 1
    return {
        "submitted": submitted,
        "approved": sum(1 for r in moderation if r["outcome"] == "approved"),
        "mod_rejected": sum(1 for r in moderation if r["outcome"] == "rejected"),
        "mod_timing": timing([r["minutes"] for r in moderation if r["minutes"] is not None], 60),
        "rejections": len(rejections),
        "rejection_categories": Counter(r["category"] for r in rejections).most_common(),
        "rejection_timing": timing(
            [r["minutes"] for r in rejections if r["minutes"] is not None], 60
        ),
        "flags": len(flags),
        "flag_reasons": sorted(
            (
                (
                    reason,
                    sum(c.values()),
                    c.get("hidden", 0),
                    c.get("dismissed", 0),
                    c.get("open", 0),
                )
                for reason, c in by_reason.items()
            ),
            key=lambda row: -row[1],
        ),
        "flag_timing": timing(
            [r["minutes"] for r in flags if r["outcome"] != "open" and r["minutes"] is not None],
            60,
        ),
    }


CSV_FIELDS = [
    ("kind", "Kind"),
    ("report", "Report"),
    ("hazard", "Hazard"),
    ("at", "Submitted / flagged"),
    ("decided", "Decided"),
    ("minutes", "Minutes to decide"),
    ("outcome", "Outcome"),
    ("category", "Reason"),
]


def to_csv(rows_, period):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in CSV_FIELDS])
    for r in rows_:
        cells = []
        for key, _ in CSV_FIELDS:
            value = r[key]
            if key in ("at", "decided"):
                value = period.local(value)
            elif value is None:
                value = ""
            cells.append(safe_cell(value))
        writer.writerow(cells)
    return out.getvalue()
