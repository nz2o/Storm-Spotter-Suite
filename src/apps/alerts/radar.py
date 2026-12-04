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
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from django.conf import settings
from django.contrib.gis.geos import Point

from apps.core.cache import cached_bytes, cached_json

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
    """HH:MM CDT in a request (the live map's radar caption, in the viewer's zone); in
    background work (Slack, no zone set) UTC plus the site's local time, "01:34Z (19:34 CST)"."""
    from django.utils import timezone

    if not iso:
        return ""
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    zone = timezone.get_current_timezone()
    if getattr(zone, "key", "UTC") in ("UTC", "Etc/UTC"):
        # Background work (Slack): UTC and the site's local time.
        from apps.slack.blocks import _z

        return _z(when, with_date=False)
    return when.astimezone(zone).strftime("%H:%M %Z")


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


# --- live map radar (home page) ---------------------------------------------------------
#
# The viewer picks a product; per-site products also need a radar site (picked on the
# map). Reflectivity and storm-relative velocity are IEM tile layers. Correlation
# coefficient isn't served as tiles anywhere, so the latest Level III N0C file for the
# site comes from NOAA's public archive and is drawn here as one image (level3.py).

MAP_PRODUCTS = {
    "mosaic": {"label": "Reflectivity (national mosaic)", "site": False},
    "N0B": {"label": "Reflectivity (single site)", "site": True},
    "N0S": {"label": "Storm-relative velocity", "site": True},
    "N0C": {"label": "Correlation coefficient", "site": True},
}
LEVEL3_IMAGE_PRODUCTS = {"N0C"}
SITE_RE = re.compile(r"^[A-Z]{3}$")


def valid_site(site):
    site = (site or "").upper()
    if not SITE_RE.match(site):
        return None
    known = {s["id"] for s in radar_sites()}
    return site if not known or site in known else None


def _archive_get(url, params=None):
    from apps.core import upstream

    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise httpx.HTTPError(f"{host} is cooling down after a rate limit")
    try:
        response = httpx.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=20)
    except httpx.TransportError:
        upstream.record(host, "timeout", detail="Level III archive")
        raise
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail="Level III archive",
    )
    response.raise_for_status()
    return response


def latest_level3_key(site, product, now=None):
    """Newest archive file name for a site/product in the last ~2 hours, or None."""
    now = now or datetime.now(UTC)

    def produce():
        keys = []
        days = {now.date(), (now - timedelta(hours=2)).date()}
        for day in sorted(days):
            prefix = f"{site}_{product}_{day:%Y_%m_%d}"
            text = _archive_get(
                settings.LEVEL3_ARCHIVE_BASE + "/",
                {"list-type": "2", "prefix": prefix, "max-keys": "1000"},
            ).text
            keys += re.findall(r"<Key>([^<]+)</Key>", text)
        keys.sort()
        if not keys:
            return None
        newest = keys[-1]
        stamp = datetime.strptime(newest[len(site) + len(product) + 2 :], "%Y_%m_%d_%H_%M_%S")
        if now - stamp.replace(tzinfo=UTC) > timedelta(hours=2):
            return None  # site down: don't show an old scan as current
        return newest

    return cached_json(f"radar:l3key:{site}:{product}", 90, produce)


def level3_png(key):
    """(png bytes, meta) for an archive file, drawn once and cached by file name."""
    from . import level3

    meta_key, png_key = f"radar:l3meta:{key}", f"radar:l3png:{key}"
    meta = cached_json(meta_key, 3600, lambda: None)
    png = cached_bytes(png_key, 3600, lambda: None)
    if meta is None or png is None:
        product = level3.parse(_archive_get(f"{settings.LEVEL3_ARCHIVE_BASE}/{key}").content)
        png = level3.render(product, level3.cc_colormap)
        south, west, north, east = level3.bounds(product)
        meta = {
            "bounds": [[south, west], [north, east]],
            "scan": product.scan_time.isoformat().replace("+00:00", "Z"),
            "elevation": product.elevation,
        }
        cached_json(meta_key, 3600, lambda: meta)
        cached_bytes(png_key, 3600, lambda: png)
    return png, meta


def map_radar(product, site=None, now=None):
    """What the live map should draw for a radar product: {kind, url, ...} or {error}."""
    now = now or datetime.now(UTC)
    info = MAP_PRODUCTS.get(product)
    if info is None:
        return {"error": "Unknown radar product."}
    base = settings.RADAR_TILE_BASE
    bucket = int(now.timestamp() // 300)
    if not info["site"]:
        try:
            valid = _hhmmz(_mosaic_time())
        except httpx.HTTPError:
            valid = ""
        return {
            "kind": "tiles",
            "url": f"{base}/nexrad-n0q-900913/{{z}}/{{x}}/{{y}}.png?t={bucket}",
            "caption": "Radar mosaic, base reflectivity" + (f" {valid}" if valid else ""),
            "attribution": "Radar: Iowa Environmental Mesonet / NWS NEXRAD",
        }
    site = valid_site(site)
    if site is None:
        return {"error": "Pick a radar site."}
    name = info["label"].lower()
    if product in LEVEL3_IMAGE_PRODUCTS:
        from . import level3

        try:
            key = latest_level3_key(site, product, now)
            if key is None:
                return {"error": f"No recent {name} from K{site}."}
            _png, meta = level3_png(key)
        except (httpx.HTTPError, ValueError, level3.Level3Error) as exc:
            logger.warning("Level III %s %s unavailable: %s", site, product, exc)
            return {"error": f"Couldn't get {name} from K{site} just now."}
        from django.urls import reverse

        return {
            "kind": "image",
            "url": reverse("map-radar-image", args=[key]),
            "bounds": meta["bounds"],
            "caption": f"K{site} {name} {_hhmmz(meta['scan'])}",
            "attribution": "Radar: NOAA NEXRAD Level III (Unidata archive)",
            "scale": level3.cc_scale(),
            "site": site,
        }
    try:
        scan = _hhmmz(_latest_scan(site, product, now))
    except httpx.HTTPError:
        scan = ""
    return {
        "kind": "tiles",
        "url": f"{base}/ridge::{site}-{product}-0/{{z}}/{{x}}/{{y}}.png?t={bucket}",
        "caption": f"K{site} {name}" + (f" {scan}" if scan else ""),
        "attribution": "Radar: Iowa Environmental Mesonet / NWS NEXRAD",
        "site": site,
    }
