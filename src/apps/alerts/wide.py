"""Alerts beyond the selected CWAs, for the live map only (owner request 2026-12-06).

Config → CWAs sets how far the map reaches:
  "cwas"     the selected CWAs only (default; what the app always did)
  "states"   everything in the selected CWAs' states (the same API response as today, so
             no extra download)
  "national" every active US alert (one bigger request per poll)

Only the selected CWAs' alerts are stored as Alert rows, posted to Slack, listed on the
Status page or kept in history. Everything else lives in one Redis snapshot that the map
reads: a styled, simplified GeoJSON feature per alert plus its bounding box, so the map
endpoint can send just what's in view. Nothing here is ever relayed.

Zone-based alerts (watches, advisories, winter, heat...) have no polygon of their own, so
they're drawn from cached zone shapes. Shapes not cached yet are fetched a few per poll
(ZONE_FETCHES_PER_POLL), most important alerts first, so a nationwide start doesn't flood
api.weather.gov; those alerts appear once their shapes are in (about 15 minutes for the
whole country the first time; shapes are kept after that).
"""

import json
import logging

import redis
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core.models import SiteSetting

from . import vtec as vtec_mod
from .models import EventType, Zone
from .offices import ensure_zone_geometries, to_multipolygon, zone_paths_from, zones_union

logger = logging.getLogger(__name__)

SETTING_KEY = "alerts.map_reach"
REACH_CHOICES = {
    "cwas": "Selected CWAs only (alerts that are posted to Slack)",
    "states": "Everything in your CWAs' states (no extra download)",
    "national": "Nationwide (larger download every poll)",
}
DEFAULT_REACH = "cwas"
SNAPSHOT_KEY = "sss:map:wide-alerts"
# Gentle on api.weather.gov: a 429 there pauses every NWS feed (your own warnings too)
# while the host cools down, so shapes trickle in (~2 a second) rather than all at once.
ZONE_FETCHES_PER_POLL = 60
MESSAGE_TYPES = {"Alert", "Update"}


def reach():
    row = SiteSetting.objects.filter(key=SETTING_KEY).first()
    value = row.value if row is not None else DEFAULT_REACH
    return value if value in REACH_CHOICES else DEFAULT_REACH


def set_reach(value, by=None):
    if value not in REACH_CHOICES:
        raise ValueError(value)
    SiteSetting.objects.update_or_create(
        key=SETTING_KEY, defaults={"value": value, "updated_by": by}
    )
    if value == "cwas":
        clear()


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3)


def clear():
    try:
        _redis().delete(SNAPSHOT_KEY)
    except redis.RedisError:
        logger.warning("Could not clear the wide-alert snapshot")


def keep():
    try:
        _redis().expire(SNAPSHOT_KEY, 3600)
    except redis.RedisError:
        pass


def _load():
    try:
        raw = _redis().get(SNAPSHOT_KEY)
    except redis.RedisError:
        return {}
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def _bbox(geometry):
    xs, ys = [], []

    def walk(coords):
        if coords and isinstance(coords[0], (int, float)):
            xs.append(coords[0])
            ys.append(coords[1])
        else:
            for c in coords:
                walk(c)

    walk(geometry["coordinates"])
    return [min(xs), min(ys), max(xs), max(ys)] if xs else None


def _event_types():
    return {e.name: e for e in EventType.objects.all()}


def _feature(feature, office, event_type, geom, storm_based):
    from apps.core.mapdata import _geometry, _iso
    from apps.slack.maps import hazard_style

    props = feature.get("properties", {})
    name = event_type.name if event_type else (props.get("event") or "Unknown")
    style = hazard_style(name, storm_based, event_type.color_hex if event_type else None)
    if storm_based:
        kind = "storm"
    elif name.lower().endswith("watch"):
        kind = "watch"
    else:
        kind = "area"
    geometry = _geometry(geom)
    if geometry is None:
        return None
    headline = (props.get("parameters", {}).get("NWSheadline") or [props.get("headline") or ""])[0]
    ends = parse_datetime(props.get("ends") or "") or parse_datetime(props.get("expires") or "")
    return {
        "type": "Feature",
        "geometry": geometry,
        "properties": {
            "id": "w:" + str(props.get("id", ""))[-24:],
            "wide": True,
            "event": name,
            "emoji": event_type.emoji if event_type else "",
            "priority": (
                event_type.priority if event_type and event_type.priority is not None else 999
            ),
            "kind": kind,
            "color": style.outline,
            "fillOpacity": round(int(style.fill[-2:], 16) / 255, 2),
            "weight": {5: 3, 4: 2.5}.get(style.width, 1.5),
            "dashed": style.dashed,
            "headline": headline,
            "area": props.get("areaDesc") or "",
            "office": office or "",
            "sent": _iso(parse_datetime(props.get("sent") or "")),
            "expires": _iso(ends),
        },
        "bbox": _bbox(geometry),
    }


def update_snapshot(features, selected_offices, client, now=None):
    """Rebuild the map snapshot from one poll's features (all offices). Features from the
    selected CWAs are skipped: they're stored and drawn as normal alerts. Work is reused
    for messages already in the last snapshot, so a poll only processes what's new."""
    from .ingest import _office_of

    now = now or timezone.now()
    previous = _load().get("by_cap", {})
    referenced = set()
    for feature in features:
        referenced.update(
            r.get("identifier") or r.get("@id") or ""
            for r in feature.get("properties", {}).get("references") or []
        )

    # Pass 1: which messages need building, and which zone shapes they still lack.
    todo, by_cap = [], {}
    for feature in features:
        props = feature.get("properties", {})
        cap_id = props.get("id")
        if (
            not cap_id
            or props.get("status") != "Actual"
            or props.get("messageType") not in MESSAGE_TYPES
            or cap_id in referenced  # superseded by a newer message in the same response
        ):
            continue
        vtecs = vtec_mod.parse_all(props.get("parameters", {}).get("VTEC"))
        office = _office_of(props, vtecs)
        if office in selected_offices:
            continue
        if cap_id in previous:
            by_cap[cap_id] = previous[cap_id]
            continue
        todo.append((feature, office))

    types = _event_types()
    zone_lists = [
        (f.get("properties", {}).get("geocode", {}).get("UGC", []) or [])
        for f, _ in todo
        if to_multipolygon(f.get("geometry")) is None
    ]
    wanted = {z for zones in zone_lists for z in zones}
    have = set(
        Zone.objects.filter(ugc__in=wanted, geom__isnull=False).values_list("ugc", flat=True)
    )

    # A few missing zone shapes per poll, most important alerts first.
    def importance(item):
        event_type = types.get(item[0].get("properties", {}).get("event") or "")
        return event_type.priority if event_type and event_type.priority is not None else 999

    fetch, paths = [], {}
    for feature, _ in sorted(todo, key=importance):
        props = feature.get("properties", {})
        paths.update(zone_paths_from(props))
        for ugc in props.get("geocode", {}).get("UGC", []) or []:
            if ugc not in have and ugc not in fetch and len(fetch) < ZONE_FETCHES_PER_POLL:
                fetch.append(ugc)
    if fetch:
        try:
            ensure_zone_geometries(fetch, client, paths)
        except Exception:
            logger.exception("Fetching zone shapes for the wide map failed")
        have = set(
            Zone.objects.filter(ugc__in=wanted, geom__isnull=False).values_list("ugc", flat=True)
        )

    # Pass 2: build the features.
    waiting = 0
    for feature, office in todo:
        props = feature.get("properties", {})
        cap_id = props["id"]
        event_type = types.get(props.get("event") or "Unknown")
        polygon = to_multipolygon(feature.get("geometry"))
        if polygon is not None:
            built = _feature(feature, office, event_type, polygon, True)
            if built:
                by_cap[cap_id] = built
            continue
        zones = props.get("geocode", {}).get("UGC", []) or []
        drawable = sorted(z for z in zones if z in have)
        missing = len(zones) - len(drawable)
        waiting += missing
        if not drawable:
            continue  # nothing to draw yet
        built = _feature(feature, office, event_type, zones_union(drawable), False)
        if built:
            if missing:
                built["partial"] = True  # rebuilt next poll, when more shapes are in
            by_cap[cap_id] = built

    # Partial ones are rebuilt next poll (more shapes may be in by then).
    snapshot = {
        "generated": now.isoformat(),
        "by_cap": {k: v for k, v in by_cap.items() if not v.get("partial")},
        "features": list(by_cap.values()),
        "waiting_zones": waiting,
    }
    try:
        _redis().set(SNAPSHOT_KEY, json.dumps(snapshot), ex=3600)
    except redis.RedisError:
        logger.warning("Could not save the wide-alert snapshot")
    return snapshot


def features_for(bbox=None, now=None):
    """Snapshot features still in effect, inside bbox (west, south, east, north) if given."""
    now = now or timezone.now()
    out = []
    for feature in _load().get("features", []):
        expires = parse_datetime(feature["properties"].get("expires") or "")
        if expires and expires <= now:
            continue
        box = feature.get("bbox")
        if (
            bbox
            and box
            and (box[2] < bbox[0] or box[0] > bbox[2] or box[3] < bbox[1] or box[1] > bbox[3])
        ):
            continue
        out.append({k: v for k, v in feature.items() if k != "partial"})
    return out


def summary():
    """For Config → CWAs: what the snapshot holds right now."""
    snap = _load()
    return {
        "count": len(snap.get("features", [])),
        "waiting_zones": snap.get("waiting_zones", 0),
        "generated": parse_datetime(snap["generated"]) if snap.get("generated") else None,
    }
