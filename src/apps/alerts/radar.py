"""Which radar imagery goes under an alert's polygon on its Slack map.

- Tornado-related alerts (event name contains "tornado"): storm-relative velocity (Level III
  N0S) from the nearest NEXRAD.
- Heat/cold alerts: no radar (city temperatures instead, see temps.py).
- Which applies is the event type's map_mode (Config → Event types); "auto" = these rules.
- Storm-based warnings (their own small polygon): super-resolution base reflectivity (N0B)
  from the nearest NEXRAD.
- Everything else (watches, county/zone products, large areas): the national base
  reflectivity mosaic (N0Q).

Imagery comes from the Iowa Environmental Mesonet's NEXRAD tile service (RIDGE). NWS's own
RIDGE2 GeoServer offers reflectivity and base velocity but no storm-relative velocity.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from django.conf import settings
from django.contrib.gis.geos import Point

from apps.core.cache import cached_json

from . import temps

logger = logging.getLogger(__name__)

PRODUCT_NAMES = {
    "N0S": "storm-relative velocity",
    "N0B": "base reflectivity",
    "N0Q": "base reflectivity",
}
USER_AGENT = "storm-spotter-suite/0.1 (radar)"


@dataclass(frozen=True)
class RadarLayer:
    tile_url: str  # XYZ template with {z}/{x}/{y}
    caption: str


def _get_json(path, params=None):
    from apps.core import upstream

    url = f"{settings.RADAR_INFO_BASE}{path}"
    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise httpx.HTTPError(f"{host} is cooling down after a rate limit")
    try:
        response = httpx.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=10)
    except httpx.TransportError:
        upstream.record(host, "timeout", detail=f"GET {path}")
        raise
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail=f"GET {path}",
    )
    response.raise_for_status()
    return response.json()


def radar_sites():
    """NEXRAD sites [{id, name, lat, lon}], cached for a day."""

    def produce():
        radars = _get_json("/json/radar.py", {"operation": "available"}).get("radars", [])
        return [
            {"id": r["id"], "name": r["name"], "lat": r["lat"], "lon": r["lon"]}
            for r in radars
            if r.get("type") == "NEXRAD"
        ]

    return cached_json("radar:sites", 86400, produce) or []


def nearest_site(point):
    """The NEXRAD site closest to a point (by geodesic-ish distance), or None."""
    best, best_d = None, None
    for site in radar_sites():
        d = Point(site["lon"], site["lat"], srid=4326).distance(point)
        if best_d is None or d < best_d:
            best, best_d = site, d
    return best


def _latest_scan(site, product, now):
    def produce():
        start = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%MZ")
        end = now.strftime("%Y-%m-%dT%H:%MZ")
        scans = _get_json(
            "/json/radar.py",
            {"operation": "list", "radar": site, "product": product, "start": start, "end": end},
        ).get("scans", [])
        return scans[-1]["ts"] if scans else None

    return cached_json(f"radar:scan:{site}:{product}", 120, produce)


def _mosaic_time():
    def produce():
        return _get_json("/data/gis/images/4326/USCOMP/n0q_0.json").get("meta", {}).get("valid")

    return cached_json("radar:mosaic:n0q", 120, produce)


def _hhmmz(iso):
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(UTC).strftime("%H:%MZ")
    except ValueError:
        return ""


def radar_layer(event, storm_based, geom, now=None):
    """RadarLayer for an alert's map, or None (temperatures / plain map, or nothing to show).
    event: EventType (uses its admin-editable map_mode) or an event name."""
    if geom is None or temps.map_mode(event) != "auto":
        return None
    event_name = getattr(event, "name", event)
    now = now or datetime.now(UTC)
    base = settings.RADAR_TILE_BASE
    tornado = "tornado" in (event_name or "").lower()
    if tornado or storm_based:
        product = "N0S" if tornado else "N0B"
        site = nearest_site(geom.point_on_surface)
        if site is None:
            return None
        try:
            scan = _hhmmz(_latest_scan(site["id"], product, now))
        except httpx.HTTPError:
            scan = ""
        caption = f"K{site['id']} {PRODUCT_NAMES[product]}" + (f" {scan}" if scan else "")
        return RadarLayer(f"{base}/ridge::{site['id']}-{product}-0/{{z}}/{{x}}/{{y}}.png", caption)
    try:
        valid = _hhmmz(_mosaic_time())
    except httpx.HTTPError:
        valid = ""
    caption = "Radar mosaic, base reflectivity" + (f" {valid}" if valid else "")
    return RadarLayer(f"{base}/nexrad-n0q-900913/{{z}}/{{x}}/{{y}}.png", caption)
