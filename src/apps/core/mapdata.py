"""GeoJSON for the live map on the home page (FR-7, 8, 55, 88).

One endpoint returns everything the map draws, so one refresh is one request:
active alerts (styled like the Slack maps), spotter reports and NWS LSRs from the last
N hours (filtered, see apps.reports.feed), and the selected CWA outlines. Geometry is
simplified and rounded; the map is a situational picture, not a survey.
"""

import json

from django.db.models import BooleanField, ExpressionWrapper, Q
from django.urls import reverse
from django.utils import timezone

from apps.alerts.models import Alert, Office
from apps.reports import feed

from .cache import cached_json

REPORT_HOURS = feed.REPORT_HOURS
DEFAULT_REPORT_HOURS = feed.DEFAULT_HOURS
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
        # An office taken off Config → CWAs takes its still-active alerts with it.
        .filter(Q(office__isnull=True) | Q(office__is_selected=True))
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


def item_feature(item):
    """A report from the feed (spotter or NWS LSR) as a map point. Public fields only:
    no notes, names or contacts."""
    return {
        "type": "Feature",
        "geometry": {
            "type": "Point",
            "coordinates": [round(item["lon"], PRECISION), round(item["lat"], PRECISION)],
        },
        "properties": {
            "id": item["id"],
            "kind": item["kind"],
            "hazard": item["hazard"],
            "label": item["label"],
            "group": item.get("hazard_label") or item["label"],
            "color": item["color"],
            "magnitude": item["magnitude"],
            "place": item["place"],
            "callsign": item["callsign"],
            "source": item["source"],
            "trained": item["trained"],
            "approximate": item.get("approximate", False),
            "observed": _iso(item["when"]),
            "test": item["test"],
            "relayed": item.get("relayed", False),
        },
    }


def report_feature(report):
    return item_feature(feed.spotter_item(report))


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


def repeater_features():
    """Active repeaters with a location (FR-11)."""
    from apps.nets.models import Repeater

    return [
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [round(r.location.x, PRECISION), round(r.location.y, PRECISION)],
            },
            "properties": {
                "callsign": r.callsign,
                "frequency": f"{r.frequency_mhz:.4f}",
                "summary": r.summary,
                "place": ", ".join(p for p in (r.city, r.state) if p),
                "organization": str(r.organization) if r.organization_id else "",
            },
        }
        for r in Repeater.objects.filter(is_active=True, location__isnull=False).select_related(
            "organization"
        )
    ]


def add_reporters(features):
    """For approved viewers: who sent each spotter report (name, callsigns, radio IDs)."""
    from apps.reports.access import reporter
    from apps.reports.models import SpotterReport

    ids = [f["properties"]["id"] for f in features if f["properties"]["kind"] == "spotter"]
    reports = {
        str(r.public_id): r
        for r in SpotterReport.objects.filter(public_id__in=ids).select_related("submitted_by")
    }
    for f in features:
        r = reports.get(f["properties"]["id"])
        if r is not None:
            f["properties"]["reporter"] = reporter(r)
    return features


def map_payload(report_filter=None, now=None, reporters=False):
    now = now or timezone.now()
    report_filter = report_filter or feed.ReportFilter()
    report_features = [
        item_feature(i)
        for i in feed.items(report_filter, now)
        if i["lat"] is not None  # a typed place nothing could find isn't drawn
    ]
    if reporters:
        add_reporters(report_features)
    return {
        "generated": _iso(now),
        "reportHours": report_filter.hours,
        "alerts": {
            "type": "FeatureCollection",
            "features": [alert_feature(a) for a in active_alerts(now) if a.geom is not None],
        },
        "reports": {"type": "FeatureCollection", "features": report_features},
        "cwas": {"type": "FeatureCollection", "features": cwa_outlines()},
        "repeaters": {"type": "FeatureCollection", "features": repeater_features()},
    }
