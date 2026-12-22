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


def active_alerts(now=None, viewer=None, tests=False):
    """Active NWS alerts. With a viewer, also the test warnings they may see; tests=True
    includes every test warning (callers check who may see each)."""
    from apps.alerts import testwarn

    now = now or timezone.now()
    if tests:
        base = Alert.with_tests.all()
    elif viewer is not None:
        base = Alert.with_tests.filter(testwarn.visible_q(viewer))
    else:
        base = Alert.objects.all()
    return (
        base.filter(status=Alert.Status.ACTIVE)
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


ALERT_SIGS = {"W": "W", "A": "A", "Y": "Y"}  # warning, watch, advisory; the rest are "S"


def alert_sig(alert):
    """W (warning), A (watch), Y (advisory) or S (statements and everything else), for the
    map's filter by kind: VTEC first, then the event type, then the event's name."""
    event = alert.event_type
    for code in (alert.vtec_significance, event.significance):
        if code:
            return ALERT_SIGS.get(code.upper(), "S")
    name = event.name.lower()
    for suffix, code in (("warning", "W"), ("watch", "A"), ("advisory", "Y")):
        if name.endswith(suffix):
            return code
    return "S"


def alert_feature(alert):
    event = alert.event_type
    return {
        "type": "Feature",
        "geometry": _geometry(alert.geom),
        "properties": {
            "id": alert.pk,
            "event": event.name,
            "sig": alert_sig(alert),
            "emoji": event.emoji,
            "priority": event.priority if event.priority is not None else 999,
            **alert_style(alert),
            "headline": alert.headline,
            "area": alert.area_desc,
            "office": alert.office_id or "",
            "sent": _iso(alert.last_sent_at),
            "expires": _iso(alert.ends_at or alert.expires_at),
            "reportUrl": f"{reverse('report')}?test={event.pk}"
            if alert.is_test
            else f"{reverse('report')}?alert={alert.pk}",
            "test": alert.is_test,
        },
    }


def _icon(entry):
    """What the map needs to draw a report-type icon (apps.reports.icons)."""
    return {"key": entry["key"], "label": entry["label"], "emoji": entry["emoji"],
            "img": entry["img"]}  # fmt: skip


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
            **({"icon": _icon(item["icon"])} if item.get("icon") else {}),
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
                # FR-62: when and how (not who: the map is public).
                "last_used": r.last_used_at.isoformat() if r.last_used_at else None,
                "last_used_via": r.get_last_used_via_display() if r.last_used_via else "",
            },
        }
        for r in Repeater.objects.filter(is_active=True, location__isnull=False).select_related(
            "organization"
        )
    ]


def add_reporters(features, viewer=None):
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
            who = reporter(r, viewer=viewer)
            who.pop("profile_id", None)  # the popup's detail view links the profile
            f["properties"]["reporter"] = who
    return features


def map_payload(report_filter=None, now=None, reporters=False, bbox=None, viewer=None):
    """bbox (west, south, east, north): the visible area, for alerts beyond the selected
    CWAs (Config → CWAs "map reach"); those are sent only for what's in view."""
    from apps.alerts import wide

    now = now or timezone.now()
    report_filter = report_filter or feed.ReportFilter()
    report_features = [
        item_feature(i)
        for i in feed.items(report_filter, now)
        if i["lat"] is not None  # a typed place nothing could find isn't drawn
    ]
    if reporters:
        from apps.accounts.sharing import Viewer

        # reporters: True (no profile sharing applied) or the viewing user.
        add_reporters(report_features, None if reporters is True else Viewer(reporters))
    from apps.uls.verify import flag_bad

    flag_bad([f["properties"] for f in report_features])  # ❌ / ‼️ marker badges (FR-186)
    reach = wide.reach()
    return {
        "generated": _iso(now),
        "reportHours": report_filter.hours,
        "alerts": {
            "type": "FeatureCollection",
            "features": [
                alert_feature(a) for a in active_alerts(now, viewer) if a.geom is not None
            ],
        },
        "alertReach": reach,
        "wideAlerts": {
            "type": "FeatureCollection",
            "features": wide.features_for(bbox, now) if reach != "cwas" else [],
        },
        "reports": {"type": "FeatureCollection", "features": report_features},
        "cwas": {"type": "FeatureCollection", "features": cwa_outlines()},
        "repeaters": {"type": "FeatureCollection", "features": repeater_features()},
    }


# --- SPC outlooks and Mesoscale Discussions (owner request 2026-12-06) ----------------------

# (view id, kind, layer in SpcProduct.raw, label) for the map's SPC picker.
SPC_VIEWS = [
    ("D1:cat", "D1", "cat", "Day 1 categorical"),
    ("D1:torn", "D1", "torn", "Day 1 tornado"),
    ("D1:wind", "D1", "wind", "Day 1 wind"),
    ("D1:hail", "D1", "hail", "Day 1 hail"),
    ("D2:cat", "D2", "cat", "Day 2 categorical"),
    ("D2:torn", "D2", "torn", "Day 2 tornado"),
    ("D2:wind", "D2", "wind", "Day 2 wind"),
    ("D2:hail", "D2", "hail", "Day 2 hail"),
    ("D3:cat", "D3", "cat", "Day 3 categorical"),
    *[(f"D48:d{n}", "D48", f"d{n}", f"Day {n} severe") for n in range(4, 9)],
    ("FW1:windrh", "FW1", "windrh", "Fire weather day 1 (wind/RH)"),
    ("FW1:dryt", "FW1", "dryt", "Fire weather day 1 (dry thunder)"),
    ("FW2:windrh", "FW2", "windrh", "Fire weather day 2 (wind/RH)"),
    ("FW2:dryt", "FW2", "dryt", "Fire weather day 2 (dry thunder)"),
]
SPC_VIEWS_BY_ID = {v[0]: v for v in SPC_VIEWS}


def current_spc(kind, now=None):
    """The latest issuance of an outlook that hasn't expired (what SPC's own page shows:
    e.g. the 06Z Day 1 as soon as it's out, though it's valid from 12Z)."""
    from apps.alerts.models import SpcProduct

    now = now or timezone.now()
    return (
        SpcProduct.objects.filter(kind=kind)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=now))
        .order_by("-issued_at")
        .first()
    )


def spc_outlook(view_id, now=None):
    """One SPC outlook layer as styled GeoJSON (SPC's own colours), or None if unknown."""
    from apps.alerts import spc

    view = SPC_VIEWS_BY_ID.get(view_id)
    if view is None:
        return None
    _, kind, layer, label = view
    product = current_spc(kind, now)
    if product is None:
        return {"view": view_id, "label": label, "product": None, "features": []}

    def produce():
        features = []
        source = (product.raw or {}).get(layer) or {}
        for props, geom in spc.layer_features(source):
            what, value = spc.hazard_label(props.get("LABEL"))
            cig = what in ("cig", "sign")
            name = props.get("LABEL2") or props.get("LABEL") or ""
            features.append(
                {
                    "type": "Feature",
                    "geometry": _geometry(geom),
                    "properties": {
                        "label": props.get("LABEL", ""),
                        "name": name,
                        "rank": props.get("DN", 0),
                        "fill": props.get("fill") or "#888888",
                        "stroke": props.get("stroke") or "#000000",
                        # Intensity groups / significant areas: hatched outline, no fill.
                        "hatched": cig,
                    },
                }
            )
        features.sort(key=lambda f: (f["properties"]["hatched"], f["properties"]["rank"]))
        return {
            "view": view_id,
            "label": label,
            "product": {
                "issued": _iso(product.issued_at),
                "validFrom": _iso(product.valid_from),
                "validTo": _iso(product.valid_to),
                "forecaster": product.forecaster,
                "url": product.source_url,
            },
            "features": features,
        }

    return cached_json(f"map:spc:{product.pk}:{layer}", 600, produce)


def spc_mds(now=None):
    """Mesoscale Discussions in effect, as outlines with their summary."""
    from apps.alerts.models import SpcProduct

    now = now or timezone.now()
    features = []
    for md in SpcProduct.objects.filter(
        kind=SpcProduct.Kind.MD, valid_to__gt=now, geom__isnull=False
    ).order_by("-issued_at"):
        details = md.details or {}
        features.append(
            {
                "type": "Feature",
                "geometry": _geometry(md.geom),
                "properties": {
                    "number": md.md_number,
                    "concerning": details.get("concerning", ""),
                    "areas": details.get("areas", ""),
                    "watch": details.get("watch_probability"),
                    "issued": _iso(md.issued_at),
                    "validTo": _iso(md.valid_to),
                    "url": md.source_url,
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}
