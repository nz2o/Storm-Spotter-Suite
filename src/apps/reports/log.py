"""Storm report log and exports (FR-81, FR-75 for spotter reports).

For the Public safety / EMA / NWS role, net control and administrators: every spotter
report across all CWAs and nets in a date range, with what net control did with it, the
sender's contact details and injuries / fatalities. Shown as a table and exported as CSV or
GeoJSON. Read-only: nothing here changes a report or posts anywhere (FR-82).
"""

import csv
import io
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import OuterRef, Prefetch, Q, Subquery
from django.utils import timezone

from .models import CasualtyReport, SpotterReport

DEFAULT_DAYS = 7
MAX_DAYS = 366
SINCE_OBSERVED = timedelta(days=3)
PAGE_ROWS = 500  # on screen; the exports have no row limit within the date range

STATUSES = {
    "": "Any (not rejected)",
    "relayed": "Relayed to NWS",
    "not_relayed": "Not relayed",
    "none": "No disposition",
    "rejected": "Rejected",
    "all": "Everything, rejected too",
}
STATUS_LABELS = {
    "relayed": "Relayed to NWS",
    "not_relayed": "Not relayed",
    "rejected": "Rejected",
    "": "",
}


@dataclass
class LogFilter:
    start: datetime  # inclusive, aware
    end: datetime  # exclusive, aware
    start_date: object
    end_date: object
    hazard: str = ""
    status: str = ""
    tests: bool = False
    # Received at or after (the API's ?since=): replaces the observed-date range.
    since: datetime | None = None

    @classmethod
    def from_query(cls, query, zone):
        """Dates are whole local days in the viewer's zone; "to" is inclusive."""
        tz = ZoneInfo(zone)
        today = timezone.now().astimezone(tz).date()

        def day(name, default):
            try:
                return datetime.strptime(query.get(name, ""), "%Y-%m-%d").date()
            except ValueError:
                return default

        end_date = day("to", today)
        start_date = day("from", end_date - timedelta(days=DEFAULT_DAYS - 1))
        if start_date > end_date:
            start_date, end_date = end_date, start_date
        if (end_date - start_date).days >= MAX_DAYS:
            start_date = end_date - timedelta(days=MAX_DAYS - 1)
        status = query.get("status", "")
        return cls(
            start=datetime.combine(start_date, time.min, tz),
            end=datetime.combine(end_date + timedelta(days=1), time.min, tz),
            start_date=start_date,
            end_date=end_date,
            hazard=query.get("hazard", "").strip(),
            status=status if status in STATUSES else "",
            tests=query.get("tests") == "1",
        )

    def querystring(self):
        from urllib.parse import urlencode

        params = {"from": self.start_date.isoformat(), "to": self.end_date.isoformat()}
        if self.hazard:
            params["hazard"] = self.hazard
        if self.status:
            params["status"] = self.status
        if self.tests:
            params["tests"] = "1"
        return urlencode(params)


def _disposition_subquery(field):
    from apps.nets.models import NetReport

    return Subquery(
        NetReport.objects.filter(report=OuterRef("pk"))
        .exclude(disposition="")
        .order_by("-disposition_at", "-pk")
        .values(field)[:1]
    )


def reports(f):
    from apps.accounts.models import UserPhone

    qs = (
        SpotterReport.objects.filter(
            # Reports are only accepted for the last 48 hours (validation.MAX_AGE), so the
            # observed bound lets the observed_at index find them (created_at has none).
            Q(created_at__gte=f.since, observed_at__gte=f.since - SINCE_OBSERVED)
            if f.since
            else Q(observed_at__gte=f.start, observed_at__lt=f.end),
            moderation_status__in=["published", "approved"],
        )
        .annotate(
            net_disposition=_disposition_subquery("disposition"),
            net_reason=_disposition_subquery("reason__label"),
            net_note=_disposition_subquery("disposition_note"),
            net_at=_disposition_subquery("disposition_at"),
            net_by_callsign=_disposition_subquery("disposition_by__callsign"),
            net_name=_disposition_subquery("net__name"),
        )
        .select_related("hazard", "submitted_by", "alert__event_type", "casualties")
        .prefetch_related(
            "observations",
            "photos",
            Prefetch(
                "submitted_by__phones",
                queryset=UserPhone.objects.order_by("-is_primary", "pk"),
            ),
        )
        .order_by("-observed_at")
    )
    if f.hazard:
        qs = qs.filter(hazard_id=f.hazard)
    if not f.tests:
        qs = qs.filter(is_test=False)
    if f.status == "rejected":
        qs = qs.filter(rejected_at__isnull=False)
    elif f.status != "all":
        qs = qs.filter(rejected_at__isnull=True)
        if f.status in ("relayed", "not_relayed"):
            qs = qs.filter(net_disposition=f.status)
        elif f.status == "none":
            qs = qs.filter(net_disposition__isnull=True)
    return qs


def row(report, zone, viewer=None, casualties_ok=True):
    """One report as a flat dict: the table, CSV and GeoJSON properties all use it."""
    from .access import reporter
    from .observations import CATEGORIES, SOURCE_SHORT, describe
    from .photos import summary as photo_summary

    casualties = None
    if casualties_ok:
        try:
            casualties = report.casualties
        except CasualtyReport.DoesNotExist:
            casualties = None
    who = reporter(report, privileged=True, viewer=viewer)
    status = "rejected" if report.rejected_at else (report.net_disposition or "")
    if report.rejected_at:
        reason, note = report.rejected_reason, ""
        decided_at, by = report.rejected_at, ""
    else:
        reason, note = report.net_reason or "", report.net_note or ""
        decided_at, by = report.net_at, report.net_by_callsign or ""
    observed_local = report.observed_at.astimezone(ZoneInfo(zone))
    lines = [describe(o) for o in report.observations.all()]
    magnitude = ""
    if report.magnitude is not None:
        magnitude = f"{report.magnitude.normalize():f}"
    return {
        "id": str(report.public_id),
        "number": report.pk,
        "observed_utc": report.observed_at.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%MZ"),
        "observed_local": f"{observed_local:%Y-%m-%d %H:%M %Z}",
        "hazard": report.hazard.label,
        "magnitude": magnitude,
        "unit": report.hazard.magnitude_unit if magnitude else "",
        "category": CATEGORIES.get(report.category, ""),
        "what": "; ".join(lines),
        "notes": report.notes,
        "photos": photo_summary(report, [p for p in report.photos.all() if p.hidden_at is None]),
        "location": report.location_text,
        "lat": round(report.location.y, 5) if report.location else None,
        "lon": round(report.location.x, 5) if report.location else None,
        "approximate": report.location_approximate,
        "source": SOURCE_SHORT.get(report.source, report.source),
        "source_name": report.source_name,
        "source_callsign": report.source_callsign,
        "source_phone": report.source_phone
        if viewer is None or viewer.report_phones(report)
        else "",
        "reporter": who["name"],
        "callsign": who["callsign"],
        "gmrs": who["gmrs"],
        "dmr_id": who["dmr_id"],
        "radio_id": who["radio_id"],
        "phone": ", ".join(who["phones"]),
        "trained": report.reporter_trained,
        "injuries": casualties.injuries if casualties else 0,
        "fatalities": casualties.fatalities if casualties else 0,
        "casualty_notes": casualties.notes if casualties else "",
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "reason": reason,
        "status_note": note,
        "status_at": (
            f"{decided_at.astimezone(ZoneInfo(zone)):%Y-%m-%d %H:%M %Z}" if decided_at else ""
        ),
        "status_by": by,
        "net": "" if report.rejected_at else (report.net_name or ""),
        "alert": report.alert.event_type.name if report.alert_id and report.alert else "",
        "test": report.is_test,
    }


CSV_FIELDS = [
    ("number", "Report #"),
    ("id", "Report ID"),
    ("observed_utc", "Observed (UTC)"),
    ("observed_local", "Observed (local)"),
    ("hazard", "Hazard"),
    ("magnitude", "Magnitude"),
    ("unit", "Unit"),
    ("category", "Category"),
    ("what", "Observations"),
    ("notes", "Notes"),
    ("photos", "Photos"),
    ("location", "Location"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    ("approximate", "Approximate location"),
    ("reporter", "Reporter"),
    ("callsign", "Callsign"),
    ("gmrs", "GMRS"),
    ("dmr_id", "DMR ID"),
    ("radio_id", "Radio ID"),
    ("phone", "Phone"),
    ("trained", "Trained spotter"),
    ("source", "Source"),
    ("source_name", "Source name"),
    ("source_callsign", "Source callsign"),
    ("source_phone", "Source phone"),
    ("injuries", "Injuries"),
    ("fatalities", "Fatalities"),
    ("casualty_notes", "Injury / fatality notes"),
    ("status_label", "Disposition"),
    ("reason", "Reason"),
    ("status_note", "Disposition note"),
    ("status_at", "Disposition time"),
    ("status_by", "Disposition by"),
    ("net", "Net"),
    ("alert", "Filed from alert"),
    ("test", "Test"),
]


def _cell(value):
    """Spreadsheet-safe: text that a spreadsheet would run as a formula gets a leading '."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r") and not _is_number(text):
        return "'" + text
    return text


def _is_number(text):
    try:
        float(text)
    except ValueError:
        return False
    return True


safe_cell = _cell  # for other CSV exports (stats)

CASUALTY_FIELDS = ("injuries", "fatalities", "casualty_notes")


def to_csv(rows, casualties_ok=True, only=None):
    """only: the fields to include (the API's public fields), else all."""
    fields = [f for f in CSV_FIELDS if casualties_ok or f[0] not in CASUALTY_FIELDS]
    if only is not None:
        fields = [f for f in fields if f[0] in only]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label for _, label in fields])
    for r in rows:
        writer.writerow([_cell(r[key]) for key, _ in fields])
    return out.getvalue()


def to_geojson(rows, casualties_ok=True):
    """Reports with a point; the rest are counted in the collection's "unlocated"."""
    features, unlocated = [], 0
    for r in rows:
        if r["lat"] is None:
            unlocated += 1
            continue
        skip = ("lat", "lon", "status_label") + (() if casualties_ok else CASUALTY_FIELDS)
        props = {k: v for k, v in r.items() if k not in skip}
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": props,
            }
        )
    return {"type": "FeatureCollection", "features": features, "unlocated": unlocated}
