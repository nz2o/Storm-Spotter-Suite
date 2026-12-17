"""Spotter training report (FR-72): whose SKYWARN training is overdue, due soon, current, or
not recorded.

Training dates are self-reported on each person's profile (first and latest course);
an administrator can also mark someone a trained spotter. How long training stays current
is a site setting (Config is this page: administrators change it here), default 2 years,
which is what most NWS offices ask of spotters.

Who's listed: approved, active accounts that have training recorded, are marked trained,
or sent a storm report in the last year (so people reporting without training show up).
"""

import csv
import io
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.db.models import Max, Q
from django.utils import timezone

from apps.core.models import SiteSetting
from apps.reports.log import safe_cell

KEY = "stats.training"
DEFAULTS = {"valid_years": 2, "soon_days": 90}
YEAR_CHOICES = [1, 2, 3, 4, 5]
SOON_CHOICES = [30, 60, 90, 180]
ACTIVE_REPORTER_DAYS = 365
STATUSES = [
    ("overdue", "Overdue"),
    ("soon", "Due soon"),
    ("none", "No training recorded"),
    ("current", "Current"),
]


def get():
    row = SiteSetting.objects.filter(key=KEY).first()
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["valid_years"] not in YEAR_CHOICES:
        value["valid_years"] = DEFAULTS["valid_years"]
    if value["soon_days"] not in SOON_CHOICES:
        value["soon_days"] = DEFAULTS["soon_days"]
    return value


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


def _add_years(day, years):
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February
        return day.replace(year=day.year + years, day=28)


def status_of(latest, today, cfg):
    """(status, due date) for a latest-training date."""
    if latest is None:
        return "none", None
    due = _add_years(latest, cfg["valid_years"])
    if due < today:
        return "overdue", due
    if due <= today + timedelta(days=cfg["soon_days"]):
        return "soon", due
    return "current", due


def _due_text(days):
    if days == 0:
        return "today"
    if days < 0:
        return f"{-days} day{'s' if days != -1 else ''} ago"
    return f"in {days} day{'s' if days != 1 else ''}"


def rows(cfg=None, today=None, status=""):
    cfg = cfg or get()
    today = today or timezone.localdate()
    since = timezone.now() - timedelta(days=ACTIVE_REPORTER_DAYS)
    users = (
        get_user_model()
        .objects.filter(is_active=True, approval_status="approved")
        .annotate(
            last_report=Max(
                "spotter_reports__observed_at",
                filter=Q(spotter_reports__is_test=False),
            )
        )
        .filter(
            Q(spotter_training_latest__isnull=False)
            | Q(spotter_training_first__isnull=False)
            | Q(trained_spotter_at__isnull=False)
            | Q(last_report__gte=since)
        )
    )
    out = []
    for user in users:
        latest = user.spotter_training_latest or user.spotter_training_first
        state, due = status_of(latest, today, cfg)
        if status and state != status:
            continue
        out.append({
            "user": user,
            "name": user.get_full_name() or user.username,
            "callsign": user.callsign or "",
            "first": user.spotter_training_first,
            "latest": latest,
            "due": due,
            "days": (due - today).days if due else None,
            "due_text": _due_text((due - today).days) if due else "",
            "status": state,
            "marked": user.trained_spotter_at,
            "last_report": user.last_report,
            "last_login": user.last_login,
        })  # fmt: skip
    order = {s: i for i, (s, _) in enumerate(STATUSES)}
    out.sort(key=lambda r: (order[r["status"]], r["due"] or date.max, r["name"].lower()))
    return out


def counts(rows_):
    found = {s: 0 for s, _ in STATUSES}
    for r in rows_:
        found[r["status"]] += 1
    return [(s, label, found[s]) for s, label in STATUSES]


CSV_FIELDS = [
    ("name", "Name"),
    ("callsign", "Callsign"),
    ("status", "Status"),
    ("first", "First training"),
    ("latest", "Latest training"),
    ("due", "Due"),
    ("marked", "Marked trained by an administrator"),
    ("last_report", "Last storm report"),
    ("last_login", "Last sign-in"),
]


def to_csv(rows_, zone):
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(zone)
    labels = dict(STATUSES)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in CSV_FIELDS])
    for r in rows_:
        cells = []
        for key, _ in CSV_FIELDS:
            value = r[key]
            if key == "status":
                value = labels[value]
            elif key in ("marked", "last_report", "last_login"):
                value = value.astimezone(tz).strftime("%Y-%m-%d %H:%M") if value else ""
            elif value is None:
                value = ""
            cells.append(safe_cell(value))
        writer.writerow(cells)
    return out.getvalue()
