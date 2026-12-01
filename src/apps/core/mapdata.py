"""GeoJSON for the live map on the home page (FR-7, 8, 55, 88).

One endpoint returns everything the map draws, so one refresh is one request:
active alerts (styled like the Slack maps), spotter reports from the last N hours, and the
selected CWA outlines. Geometry is simplified and rounded; the map is a situational
picture, not a survey.
"""

import json
from datetime import timedelta

from django.db.models import BooleanField, ExpressionWrapper, Q
from django.urls import reverse
from django.utils import timezone

from apps.alerts.models import Alert, Office
from apps.reports.models import SpotterReport, hazard_color

from .cache import cached_json

REPORT_HOURS = (1, 3, 6, 12, 24, 48)
DEFAULT_REPORT_HOURS = 24
MAX_REPORTS = 500
SIMPLIFY_DEGREES = 0.002  # ~200 m
OUTLINE_SIMPLIFY_DEGREES = 0.005
PRECISION = 4  # ~10 m


def _geometry(geom, tolerance=SIMPLIFY_DEGREES):
    if geom is None:
        return None
    simple = geom.simplify(tolerance, preserve_topology=True)
    if simple.empty:
        simple = geom
    data = json.loads(simple.geojson)

    def rnd(coords):
        if coords and isinstance(coords[0], (int, float)):
            return [round(c, PRECISION) for c in coords]
        return [rnd(c) for c in coords]

    data["coordinates"] = rnd(data["coordinates"])
    return data


def _iso(when):
    return when.isoformat().replace("+00:00", "Z") if when else None


def active_alerts(now=None):
    now = now or timezone.now()
    return (
        Alert.objects.filter(status=Alert.Status.ACTIVE)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .select_related("event_type", "office")
        .annotate(
            # Storm-based = the CAP message carried its own polygon (same test as the relay).
            storm_based=ExpressionWrapper(
                Q(latest_version__raw__has_key="geometry") & ~Q(latest_version__raw__geometry=None),
                output_field=BooleanField(),
            )
        )
        .order_by("event_type__priority", "-last_sent_at")
    )


def alert_style(alert):
    """Leaflet style for an alert, matching the Slack map styling (FR-88)."""
    from apps.slack.maps import hazard_style

    event = alert.event_type
    storm_based = bool(getattr(alert, "storm_based", False))
    style = hazard_style(event.name, storm_based, event.color_hex)
    if storm_based:
        kind = "storm"
    elif event.name.lower().endswith("watch"):
        kind = "watch"
    else:
        kind = "area"
    return {
        "kind": kind,
        "color": style.outline,
        "fillOpacity": round(int(style.fill[-2:], 16) / 255, 2),
        "weight": {5: 3, 4: 2.5}.get(style.width, 1.5),
        "dashed": style.dashed,
    }


def alert_feature(alert):
    event = alert.event_type
    return {
        "type": "Feature",
        "geometry": _geometry(alert.geom),
        "properties": {
            "id": alert.pk,
            "event": event.name,
            "emoji": event.emoji,
            "priority": event.priority if event.priority is not None else 999,
            **alert_style(alert),
            "headline": alert.headline,
            "area": alert.area_desc,
            "office": alert.office_id or "",
            "sent": _iso(alert.last_sent_at),
            "expires": _iso(alert.ends_at or alert.expires_at),
            "reportUrl": f"{reverse('report')}?alert={alert.pk}",
        },
    }


def recent_reports(hours, now=None):
    now = now or timezone.now()
    return (
        SpotterReport.objects.filter(
            observed_at__gte=now - timedelta(hours=hours),
            moderation_status__in=["published", "approved"],
        )
        .select_related("hazard")
        .order_by("-observed_at")[:MAX_REPORTS]
    )


def report_feature(report):
    hazard = report.hazard
    magnitude = None
    if report.magnitude is not None:
        magnitude = f"{report.magnitude.normalize():f} {hazard.magnitude_unit}".strip()
    return {
        "type": "Feature",
        "geometry": {
            "type": "Point",
            "coordinates": [
                round(report.location.x, PRECISION),
                round(report.location.y, PRECISION),
            ],
        },
        # Same fields as the public "Recent reports" panel: no notes, names or contacts.
        "properties": {
            "id": str(report.public_id),
            "hazard": hazard.code,
            "label": hazard.label,
            "color": hazard_color(hazard.code),
            "magnitude": magnitude,
            "place": report.location_text,
            "callsign": report.reporter_callsign,
            "observed": _iso(report.observed_at),
            "test": report.is_test,
        },
    }


def cwa_outlines():
    """Selected CWA boundaries; they change only when an admin changes the selection."""
    offices = list(
        Office.objects.filter(is_selected=True)
        .exclude(boundary__isnull=True)
        .order_by("code")
        .values_list("code", flat=True)
    )
    key = "map:cwa-outlines:" + ",".join(offices)

    def produce():
        return [
            {
                "type": "Feature",
                "geometry": _geometry(o.boundary, OUTLINE_SIMPLIFY_DEGREES),
                "properties": {"code": o.code, "name": o.name, "primary": o.is_primary},
            }
            for o in Office.objects.filter(code__in=offices)
        ]

    return cached_json(key, 3600, produce) or []


def map_payload(hours=DEFAULT_REPORT_HOURS, now=None):
    now = now or timezone.now()
    return {
        "generated": _iso(now),
        "reportHours": hours,
        "alerts": {
            "type": "FeatureCollection",
            "features": [alert_feature(a) for a in active_alerts(now) if a.geom is not None],
        },
        "reports": {
            "type": "FeatureCollection",
            "features": [report_feature(r) for r in recent_reports(hours, now)],
        },
        "cwas": {"type": "FeatureCollection", "features": cwa_outlines()},
    }
