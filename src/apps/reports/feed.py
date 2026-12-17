"""Recent storm reports for the public view: spotter reports and NWS Local Storm Reports
together, with one filter used by both the "Recent reports" panel and the live map.

Spotter reports are user-submitted (marked when net control relayed them to the NWS);
LSRs come from the NWS. Reports net control rejected are left out.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from django.utils import timezone

from . import icons
from .models import HazardType, SpotterReport, hazard_color

REPORT_HOURS = (1, 3, 6, 12, 24, 48)
DEFAULT_HOURS = 24
MAX_ITEMS = 500
SOURCES = ("spotter", "lsr")
OTHER = "other"  # LSR types that aren't one of the spotter hazards (snow, heavy rain, ...)
OTHER_LABEL = "Other (NWS)"
OTHER_COLOR = "#B0B0B0"


def lsr_hazard(event_type):
    """Spotter hazard code for an LSR's wording ("TSTM WND DMG" -> "wind_damage")."""
    t = (event_type or "").upper()
    if t in ("TORNADO", "FUNNEL CLOUD", "WALL CLOUD", "WATERSPOUT"):
        return "tornado_funnel"
    if "HAIL" in t:
        return "hail"
    if "FLOOD" in t:
        return "flooding"
    if "WND" in t or "WIND" in t or "DOWNBURST" in t:
        return "wind_damage"
    return OTHER


@dataclass(frozen=True)
class ReportFilter:
    hours: int = DEFAULT_HOURS
    sources: frozenset = field(default_factory=lambda: frozenset(SOURCES))
    hazards: frozenset | None = None  # None = every hazard
    trained_only: bool = False  # spotter reports from trained spotters only (LSRs unaffected)
    tests: bool = True

    @classmethod
    def from_query(cls, params):
        """From the panel's filter form. Without `f`, the defaults (everything, 24 h)."""
        try:
            hours = int(params.get("hours", DEFAULT_HOURS))
        except (TypeError, ValueError):
            hours = DEFAULT_HOURS
        if hours not in REPORT_HOURS:
            hours = DEFAULT_HOURS
        if not params.get("f"):
            return cls(hours=hours)
        return cls(
            hours=hours,
            sources=frozenset(s for s in params.getlist("source") if s in SOURCES),
            hazards=frozenset(params.getlist("hazard")),
            trained_only=params.get("trained") == "1",
            tests=params.get("tests") == "1",
        )

    def wants(self, hazard_code):
        return self.hazards is None or hazard_code in self.hazards


def hazard_choices():
    """(code, label) for the filter: the active spotter hazards, then "Other (NWS)"."""
    return [
        *HazardType.objects.filter(is_active=True).values_list("code", "label"),
        (OTHER, OTHER_LABEL),
    ]


def _magnitude(value, unit):
    if value is None:
        return None
    return f"{value.normalize():f} {unit or ''}".strip()


def spotter_item(report):
    from .observations import SOURCE_SHORT, short_label

    hazard = report.hazard
    obs = list(report.observations.all())
    location = report.location
    return {
        "kind": "spotter",
        "id": str(report.public_id),
        "hazard": hazard.code,
        "hazard_label": hazard.label,  # the map legend groups spotter reports by this
        "label": short_label(obs) if obs else hazard.label,
        "color": hazard_color(hazard.code),
        "icon": icons.choose([o.kind for o in obs], hazard.code),
        "magnitude": None if obs else _magnitude(report.magnitude, hazard.magnitude_unit),
        "place": report.location_text,
        "lat": location.y if location is not None else None,
        "lon": location.x if location is not None else None,
        "approximate": report.location_approximate,
        "when": report.observed_at,
        "callsign": report.reporter_callsign,
        "trained": report.reporter_trained,
        "test": report.is_test,
        "relayed": bool(getattr(report, "relayed_nws", False)),
        # Only the kind of source: third parties' names and phones are never public.
        "source": "" if report.source == "self" else SOURCE_SHORT.get(report.source, ""),
    }


def lsr_item(lsr):
    code = lsr_hazard(lsr.event_type)
    place = lsr.location + (f", {lsr.county} {lsr.state}".rstrip() if lsr.county else "")
    return {
        "kind": "lsr",
        "id": f"lsr-{lsr.pk}",
        "hazard": code,
        "label": lsr.event_type.title(),
        "color": hazard_color(code) if code != OTHER else OTHER_COLOR,
        "magnitude": _magnitude(lsr.magnitude, lsr.magnitude_units),
        "place": place,
        "lat": lsr.geom.y,
        "lon": lsr.geom.x,
        "when": lsr.event_at,
        "callsign": "",
        "trained": False,
        "test": False,
        "relayed": False,
        "source": lsr.source,
        "office": lsr.office_id,
        "approximate": False,
    }


def _spotter_reports(f, since, until=None):
    from django.db.models import Exists, OuterRef

    from apps.nets.models import NetReport

    qs = SpotterReport.objects.filter(
        observed_at__gte=since,
        moderation_status__in=["published", "approved"],
        rejected_at__isnull=True,
    )
    if until is not None:
        qs = qs.filter(observed_at__lte=until)
    qs = qs.annotate(
        relayed_nws=Exists(NetReport.objects.filter(report=OuterRef("pk"), disposition="relayed"))
    )
    if f.hazards is not None:
        qs = qs.filter(hazard_id__in=f.hazards)
    if f.trained_only:
        qs = qs.filter(reporter_trained=True)
    if not f.tests:
        qs = qs.filter(is_test=False)
    return (
        qs.select_related("hazard")
        .prefetch_related("observations")
        .order_by("-observed_at")[:MAX_ITEMS]
    )


def _lsrs(f, since, until=None):
    from apps.alerts.models import LocalStormReport

    rows = LocalStormReport.objects.filter(event_at__gte=since)
    if until is not None:
        rows = rows.filter(event_at__lte=until)
    rows = rows.order_by("-event_at")[:MAX_ITEMS]
    return [r for r in rows if f.wants(lsr_hazard(r.event_type))]


def items(f=None, now=None, limit=MAX_ITEMS, since=None, until=None):
    """Filtered reports, newest first. since/until: an explicit window (map playback)
    instead of the filter's last-N-hours."""
    f = f or ReportFilter()
    since = since or (now or timezone.now()) - timedelta(hours=f.hours)
    out = []
    if "spotter" in f.sources:
        out += [spotter_item(r) for r in _spotter_reports(f, since, until)]
    if "lsr" in f.sources:
        out += [lsr_item(r) for r in _lsrs(f, since, until)]
    out.sort(key=lambda i: i["when"], reverse=True)
    return out[:limit]
