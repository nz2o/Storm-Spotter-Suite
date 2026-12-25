"""Which radar imagery goes under an alert's polygon on its Slack map.

- Tornado-related alerts (event name contains "tornado"): storm-relative velocity (Level III
  N0S) from the nearest NEXRAD.
- Heat/cold alerts: no radar (city temperatures instead, see temps.py).
- Which applies is the event type's map_mode (Config → Map → Event types); "auto" = these rules.
- Storm-based warnings (their own small polygon): super-resolution base reflectivity (N0B)
  from the nearest NEXRAD.
- Everything else (watches, county/zone products, large areas): the national base
  reflectivity mosaic (N0Q).

Imagery comes from the Iowa Environmental Mesonet's NEXRAD tile service (RIDGE) while its
data are current; when IEM stops updating (as in a busy outbreak) or can't be reached, from
the NWS's own GeoServer (opengeo.ncep.noaa.gov: the MRMS mosaic and each radar's super-res
reflectivity; it has base velocity but no storm-relative velocity).

The live map (map_radar, further down) prefers Level II, the radar's full-resolution data,
drawn here from NOAA's real-time feed on AWS (level2.py), and falls back to Level III.
"""

import logging
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from django.conf import settings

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
    tile_url: str  # XYZ template with {z}/{x}/{y}, or a WMS GetMap URL with {bbox}
    caption: str
    attribution: str = "Radar: IEM / NWS NEXRAD"
    fallback: "RadarLayer | None" = None  # tried when no tile of this one could be fetched
    # Drawn here instead of fetched as tiles: render(static_map) -> RGBA image or None.
    render: object = None


# The radar's ICAO id: most are K + the 3-letter id; Alaska, Hawaii and Guam use P, Puerto
# Rico T, and the sites in Korea and Okinawa R.
_ICAO_PREFIX = {
    **dict.fromkeys(("ABC", "ACG", "AEC", "AHG", "AIH", "AKC", "APD"), "P"),
    **dict.fromkeys(("HKI", "HKM", "HMO", "HWA", "GUA"), "P"),
    "JUA": "T",
    **dict.fromkeys(("KJK", "KSG", "ODN"), "R"),
}


def icao(site):
    return _ICAO_PREFIX.get(site, "K") + site


def icao_prefixes():
    """{site: prefix} for the sites that aren't K, for the map's site labels."""
    return dict(_ICAO_PREFIX)


# Radar age limits (scan time to now). A source whose newest scan is older than RADAR_FRESH
# is passed over for the next; if none has a scan that recent (clear-air scans can be ~10
# minutes apart), the live map shows the newest scan up to RADAR_USABLE old, labelled with
# its age.
RADAR_FRESH = timedelta(minutes=7)
RADAR_USABLE = timedelta(minutes=30)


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

    try:
        sites = cached_json("radar:sites", 86400, produce)
    except (httpx.HTTPError, ValueError, KeyError):
        logger.info("IEM radar site list unavailable; using the built-in list", exc_info=True)
        sites = None
    return sites or _builtin_sites()


def _builtin_sites():
    """The NEXRAD network as shipped (data/nexrad_sites.json), for when IEM is down."""
    import json
    from pathlib import Path

    path = Path(__file__).parent / "data" / "nexrad_sites.json"
    return json.loads(path.read_text())


def nearest_site(point):
    """The NEXRAD site closest to a point, or None. Degrees of longitude are scaled by the
    cosine of the latitude, so it holds up away from the equator (a plain degree distance
    favoured radars east or west of the point)."""
    scale = math.cos(math.radians(point.y))
    best, best_d = None, None
    for site in radar_sites():
        d = ((site["lon"] - point.x) * scale) ** 2 + (site["lat"] - point.y) ** 2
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
        # Background work (Slack): the site's local time.
        from apps.slack.blocks import _z

        return _z(when, with_date=False)
    return when.astimezone(zone).strftime("%H:%M %Z")


def _fresh(iso, now, limit=RADAR_FRESH):
    if not iso:
        return False
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return False
    return now - when <= limit


def _iem_mosaic_ok(now, max_age=RADAR_FRESH):
    try:
        return _fresh(_mosaic_time(), now, max_age)
    except httpx.HTTPError:
        return False


def _iem_scan(site, product, now, max_age=RADAR_FRESH):
    """IEM's newest scan time for a site/product if it's current, else None."""
    try:
        scan = _latest_scan(site, product, now)
    except httpx.HTTPError:
        return None
    return scan if _fresh(scan, now, max_age) else None


# --- NWS GeoServer (opengeo.ncep.noaa.gov) ------------------------------------------------

NOAA_ATTRIBUTION = "Radar: NOAA / NWS (opengeo.ncep.noaa.gov)"
NOAA_LAYERS = {"N0B": "sr_bref", "N0U": "sr_bvel"}


def _noaa_workspace_layer(site, product):
    """(workspace, layer) on the NWS GeoServer; site None = the CONUS MRMS mosaic."""
    if site is None:
        return "conus", "conus_bref_qcd"
    ws = icao(site).lower()
    return ws, f"{ws}_{NOAA_LAYERS[product]}"


def _noaa_time(workspace, layer):
    """Newest image time the GeoServer has for a layer (its WMS time default), cached."""

    def produce():
        url = f"{settings.RADAR_NOAA_WMS_BASE}/{workspace}/{layer}/ows"
        text = _archive_get(url, {"service": "WMS", "request": "GetCapabilities"}).text
        found = re.search(r'<Dimension[^>]*name="time"[^>]*default="([^"]+)"', text)
        return found.group(1) if found else None

    return cached_json(f"radar:noaa:{layer}", 90, produce)


def _noaa_wms_template(workspace, layer):
    return (
        f"{settings.RADAR_NOAA_WMS_BASE}/{workspace}/ows?service=WMS&request=GetMap"
        f"&version=1.3.0&layers={layer}&styles=&crs=EPSG:3857&bbox={{bbox}}"
        "&width=256&height=256&format=image/png&transparent=true"
    )


# --- Level II velocity for tornado maps (see apps.slack.relay.upgrade_alert_map) ----------

_MOTION_RE = re.compile(r"(\d{1,3})DEG\W{1,4}(\d{1,3})KT")


def storm_motion(version):
    """(degrees the storm moves from, knots) from the warning's TIME...MOT...LOC line or the
    API's eventMotionDescription, or None."""
    props = ((version.raw or {}).get("properties") or {}) if version else {}
    params = props.get("parameters") or {}
    texts = list(params.get("eventMotionDescription") or [])
    texts += [props.get("nwwsText") or "", (version.description or "") if version else ""]
    for text in texts:
        found = _MOTION_RE.search(text or "")
        if found:
            return int(found[1]) % 360, int(found[2])
    return None


def storm_relative(sweep, motion):
    """Radial velocity (m/s) minus the storm's motion along each radial."""
    import numpy as np

    from .level3 import KT

    values = sweep.values()
    if not motion:
        return values
    deg_from, knots = motion
    toward = np.radians((deg_from + 180) % 360)
    centres = np.radians(sweep.azimuths.astype(np.float64) + sweep.widths / 2)
    along = (knots / KT) * np.cos(centres - toward)  # + = away from the radar
    return values - along[:, None].astype(np.float32)


def _static_box(static_map):
    """(south, west, north, east) shown by a staticmap.StaticMap after render()."""
    import math

    n, tile = 2**static_map.zoom, static_map.tile_size

    def lon(px):
        return (static_map.x_center + (px - static_map.width / 2) / tile) / n * 360.0 - 180.0

    def lat(py):
        y = static_map.y_center + (py - static_map.height / 2) / tile
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))

    return lat(static_map.height), lon(0), lat(0), lon(static_map.width)


def l2_velocity_layer(version, geom, now=None):
    """RadarLayer drawing the nearest radar's Level II lowest-tilt velocity, made
    storm-relative with the warning's own storm motion (base velocity if it has none);
    None when no Level II scan under RADAR_FRESH old is to be had."""
    from . import level3

    now = now or datetime.now(UTC)
    site = nearest_site(geom.point_on_surface)
    if site is None:
        return None
    found = l2_latest(site["id"], "VEL", now, RADAR_FRESH)
    if found is None:
        return None
    _stamp, sweep, _feed = found
    if now - sweep.scan_time > RADAR_FRESH:
        return None
    motion = storm_motion(version)
    values = storm_relative(sweep, motion)

    def draw(static_map):
        return level3.render(
            sweep, level3.vel_colormap, size=static_map.width, height=static_map.height,
            box=_static_box(static_map), values=values, as_image=True,
        )  # fmt: skip

    when = _hhmmz(sweep.scan_time.isoformat().replace("+00:00", "Z"))
    if motion:
        name = f"storm-relative velocity (storm motion {motion[0]}° {motion[1]} kt)"
    else:
        name = "base velocity"
    return RadarLayer(
        "",
        f"{icao(site['id'])} {name} {sweep.elevation:.1f}° {when} · Level II",
        "Radar: NOAA NEXRAD Level II",
        render=draw,
    )


def radar_layer(event, storm_based, geom, now=None):
    """RadarLayer for an alert's map, or None (temperatures / plain map, or nothing to show).
    event: EventType (uses its admin-editable map_mode) or an event name.

    IEM while it's current, else (or if its tiles can't be fetched) the NWS GeoServer. The
    GeoServer has no storm-relative velocity: a tornado map then shows base velocity."""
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
        sid = site["id"]
        noaa_product = "N0U" if tornado else "N0B"
        ws, layer = _noaa_workspace_layer(sid, noaa_product)
        try:
            noaa_scan = _hhmmz(_noaa_time(ws, layer))
        except httpx.HTTPError:
            noaa_scan = ""
        noaa_name = "base velocity" if tornado else PRODUCT_NAMES["N0B"]
        noaa = RadarLayer(
            _noaa_wms_template(ws, layer),
            f"{icao(sid)} {noaa_name}" + (f" {noaa_scan}" if noaa_scan else ""),
            NOAA_ATTRIBUTION,
        )
        scan = _iem_scan(sid, product, now)
        if scan is None:
            return noaa  # IEM behind or down
        caption = f"{icao(sid)} {PRODUCT_NAMES[product]} {_hhmmz(scan)}".rstrip()
        return RadarLayer(
            f"{base}/ridge::{sid}-{product}-0/{{z}}/{{x}}/{{y}}.png", caption, fallback=noaa
        )
    try:
        noaa_valid = _hhmmz(_noaa_time("conus", "conus_bref_qcd"))
    except httpx.HTTPError:
        noaa_valid = ""
    noaa = RadarLayer(
        _noaa_wms_template("conus", "conus_bref_qcd"),
        "Radar mosaic (MRMS), base reflectivity" + (f" {noaa_valid}" if noaa_valid else ""),
        NOAA_ATTRIBUTION,
    )
    if not _iem_mosaic_ok(now):
        return noaa
    caption = f"Radar mosaic, base reflectivity {_hhmmz(_mosaic_time())}".rstrip()
    return RadarLayer(f"{base}/nexrad-n0q-900913/{{z}}/{{x}}/{{y}}.png", caption, fallback=noaa)


# --- live map radar (home page) ---------------------------------------------------------
#
# The viewer picks a product and, for per-site products, a radar site (picked on the map),
# and optionally a source. Each product has an order of sources; the first that has current
# data is drawn, and the caption says which one it was:
#
# - "l2": Level II from NOAA's real-time chunks on AWS, else its complete volume files,
#   decoded here (level2.py) and served as our own map tiles (map_radar_tile);
# - "iem": Level III tiles from the Iowa Environmental Mesonet, while they're current;
# - "noaa": Level III from NOAA: the NWS GeoServer's WMS (reflectivity, base velocity,
#   the MRMS mosaic), or a Level III file from NOAA's archive on AWS drawn here as one
#   image (correlation coefficient, differential reflectivity; level3.py).
#
# "auto" (the default) goes Level II first; choosing a source moves it to the front.

MAP_PRODUCTS = {
    "mosaic": {"label": "Reflectivity (national mosaic)", "site": False},
    "N0B": {"label": "Reflectivity (single site)", "site": True},
    "N0U": {"label": "Base velocity", "site": True},
    "N0S": {"label": "Storm-relative velocity", "site": True},
    "N0C": {"label": "Correlation coefficient", "site": True},
    "N0X": {"label": "Differential reflectivity (ZDR)", "site": True},
}
MAP_SOURCES = {
    "auto": "Best available (Level II first)",
    "l2": "Level II (NOAA real-time)",
    "iem": "Level III (Iowa Environmental Mesonet)",
    "noaa": "Level III (NOAA / NWS)",
}
# Per product: the sources in default order, as (source, method) pairs.
SOURCE_ORDER = {
    "mosaic": [("iem", "iem"), ("noaa", "wms")],
    "N0B": [("l2", "REF"), ("iem", "iem"), ("noaa", "wms")],
    "N0U": [("l2", "VEL"), ("iem", "iem"), ("noaa", "wms")],
    # Storm-relative velocity is a Level III product; without it, base velocity (labelled).
    "N0S": [("iem", "iem"), ("l2", "VEL"), ("noaa", "wms")],
    "N0C": [("l2", "RHO"), ("noaa", "archive")],
    "N0X": [("l2", "ZDR"), ("noaa", "archive")],
}
LEVEL3_IMAGE_PRODUCTS = {"N0C", "N0X"}
SITE_RE = re.compile(r"^[A-Z]{3}$")
L2_MOMENT_NAMES = {
    "REF": "reflectivity",
    "VEL": "base velocity",
    "RHO": "correlation coefficient",
    "ZDR": "differential reflectivity",
}


def valid_site(site):
    site = (site or "").upper()
    if not SITE_RE.match(site):
        return None
    known = {s["id"] for s in radar_sites()}
    return site if not known or site in known else None


def _archive_get(url, params=None, detail="radar data"):
    from apps.core import upstream

    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise httpx.HTTPError(f"{host} is cooling down after a rate limit")
    try:
        response = httpx.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=20)
    except httpx.TransportError:
        upstream.record(host, "timeout", detail=detail)
        raise
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail=detail,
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


def level3_png(key, palette=None):
    """(png bytes, meta) for an archive file, drawn once per palette and cached by file name."""
    from . import level3, palettes

    palette = palette or palettes.get("ZDR" if "_N0X_" in key else "RHO")
    look = f"{palette.id}{palette.version}"
    meta_key, png_key = f"radar:l3meta:{key}", f"radar:l3png:{key}:{look}"
    meta = cached_json(meta_key, 3600, lambda: None)
    png = cached_bytes(png_key, 3600, lambda: None)
    if meta is None or png is None:
        product = level3.parse(_archive_get(f"{settings.LEVEL3_ARCHIVE_BASE}/{key}").content)
        png = level3.render(product, palette.colormap)
        south, west, north, east = level3.bounds(product)
        meta = {
            "bounds": [[south, west], [north, east]],
            "scan": product.scan_time.isoformat().replace("+00:00", "Z"),
            "elevation": product.elevation,
        }
        cached_json(meta_key, 3600, lambda: meta)
        cached_bytes(png_key, 3600, lambda: png)
    return png, meta


# --- Level II (real-time chunks, else complete volumes) -----------------------------------


def _s3_list(base, prefix, delimiter=None):
    """(keys, common prefixes) of a public S3 bucket listing."""
    params = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
    if delimiter:
        params["delimiter"] = delimiter
    text = _archive_get(base + "/", params, detail="Level II").text
    keys = re.findall(r"<Key>([^<]+)</Key>", text)
    prefixes = re.findall(r"<Prefix>([^<]+)</Prefix>", text)
    return keys, [p for p in prefixes if p != prefix]


def l2_volumes(site, now=None, max_age=RADAR_USABLE):
    """The newest two real-time volumes of a radar, newest first: [{"stamp", "keys"}].

    The chunk bucket keeps one folder per volume, numbered 1–999 and wrapping, plus a few
    stale leftovers; the newest is at the end of a run of consecutive numbers, so only the
    folders that end a run are looked into."""
    now = now or datetime.now(UTC)
    base, radar = settings.LEVEL2_CHUNKS_BASE, icao(site)

    def produce():
        _keys, folders = _s3_list(base, f"{radar}/", "/")
        numbers = {int(f.split("/")[1]) for f in folders if f.split("/")[1].isdigit()}
        candidates = []
        for n in numbers:
            if (n % 999) + 1 in numbers:
                continue  # not the end of a run
            keys, _ = _s3_list(base, f"{radar}/{n}/")
            if keys:
                candidates.append((keys[0].split("/")[2][:15], n, keys))
        if not candidates:
            return []
        stamp, n, keys = max(candidates)
        volumes = [{"stamp": stamp, "keys": keys}]
        previous = n - 1 if n > 1 else 999
        if previous in numbers:
            keys, _ = _s3_list(base, f"{radar}/{previous}/")
            if keys:
                volumes.append({"stamp": keys[0].split("/")[2][:15], "keys": keys})
        return volumes

    volumes = cached_json(f"radar:l2vols:{radar}", 20, produce) or []
    fresh = []
    for volume in volumes:
        when = datetime.strptime(volume["stamp"], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
        if now - when <= max_age:
            fresh.append(volume)
    return fresh


# Scan modes (volume coverage patterns): what the radar is doing and about how long one
# volume takes. The real interval comes from consecutive volume start times when known.
VCP_MODES = {
    12: ("severe weather", 270),
    212: ("severe weather", 280),
    215: ("precipitation", 360),
    112: ("precipitation", 330),
    121: ("precipitation", 330),
    35: ("clear air", 420),
    31: ("clear air, long pulse", 600),
    32: ("clear air", 600),
}
# About how long after a volume starts each source has its lowest-tilt image, seconds.
ARRIVAL_LAG = {"l2": 75, "iem": 150, "noaa": 120}
MOSAIC_CYCLE = {"iem": (300, 120), "noaa": (120, 60)}  # (every, then processing), seconds


def radar_timing(site, now=None):
    """The radar's scan mode and cadence from its Level II feed: {"vcp", "mode",
    "interval" (s), "start" (newest volume start, ISO)}, or None if the feed is down."""
    from . import level2

    now = now or datetime.now(UTC)
    try:
        volumes = l2_volumes(site, now)
    except Exception:  # noqa: BLE001  no timing is fine
        logger.info("Radar timing for %s unavailable", site, exc_info=True)
        return None
    if not volumes:
        return None

    def start(volume):
        return datetime.strptime(volume["stamp"], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)

    newest = volumes[0]
    vcp = None
    start_key = next((k for k in newest["keys"] if k.endswith("-S")), None)
    if start_key:
        url = f"{settings.LEVEL2_CHUNKS_BASE}/{start_key}"
        try:
            vcp = cached_json(
                f"radar:vcp:{icao(site)}:{newest['stamp']}",
                3600,
                lambda: level2.vcp_of(_archive_get(url, detail="Level II").content),
            )
        except Exception:  # noqa: BLE001
            logger.info("VCP for %s unavailable", site, exc_info=True)
    mode, nominal = VCP_MODES.get(vcp, ("", 300))
    interval = nominal
    if len(volumes) > 1:
        gap = (start(newest) - start(volumes[1])).total_seconds()
        if 120 <= gap <= 900:
            interval = gap
    return {
        "vcp": vcp,
        "mode": mode,
        "interval": int(interval),
        "start": start(newest).isoformat().replace("+00:00", "Z"),
    }


def _parse_iso(iso):
    try:
        return datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def next_scan(result, site, now):
    """When the shown source should have its next image: ISO time, and the radar's mode
    ("VCP 212 · severe weather") when known. From the shown scan's time, the radar's
    cadence (Level II volume starts) and the source's usual delay."""
    scan = _parse_iso(result.get("scan"))
    if scan is None:
        return None, ""
    source = result.get("source", "noaa")
    if site is None:  # mosaic: fixed cycle
        every, processing = MOSAIC_CYCLE["noaa" if result.get("kind") == "wms" else "iem"]
        return _iso(scan + timedelta(seconds=every + processing)), ""
    lag = timedelta(seconds=ARRIVAL_LAG.get(source, 120))
    timing = radar_timing(site, now)
    if timing is None:
        return _iso(scan + timedelta(seconds=300) + lag), ""
    interval = timedelta(seconds=timing["interval"])
    newest = _parse_iso(timing["start"])
    # The newest volume has already started but isn't shown yet: its tilt is next.
    following = newest if newest - scan > timedelta(seconds=30) else newest + interval
    mode = f"VCP {timing['vcp']} · {timing['mode']}" if timing["vcp"] else ""
    if timing["vcp"] and not timing["mode"]:
        mode = f"VCP {timing['vcp']}"
    return _iso(following + lag), mode


def _iso(when):
    return when.isoformat(timespec="seconds").replace("+00:00", "Z")


def _l2_sweep_key(site, stamp, moment):
    return f"radar:l2sweep:{icao(site)}:{stamp}:{moment.strip()}"


_SWEEPS = {}  # this process's recently decoded sweeps, so map tiles don't reload them


def l2_cached_sweep(site, stamp, moment):
    """A decoded sweep from the cache (for drawing tiles), or None."""
    from . import level2

    key = _l2_sweep_key(site, stamp, moment)
    if key in _SWEEPS:
        return _SWEEPS[key]
    blob = cached_bytes(key, 3600, lambda: None)
    if blob is None:
        return None
    sweep = level2.loads(blob)
    if len(_SWEEPS) >= 12:
        _SWEEPS.pop(next(iter(_SWEEPS)))
    _SWEEPS[key] = sweep
    return sweep


def _l2_decode(site, stamp, moment, raw_chunks, pending_key):
    """Decode the lowest sweep; cache it (an hour) or that it isn't there yet (briefly)."""
    from . import level2

    key = _l2_sweep_key(site, stamp, moment)
    if cached_json(pending_key, 60, lambda: None):
        return None
    sweep = level2.lowest_sweep(raw_chunks, moment)
    if sweep is None:
        cached_json(pending_key, 60, lambda: True)
        return None
    cached_bytes(key, 3600, lambda: level2.dumps(sweep))
    return sweep


def l2_latest(site, moment, now=None, max_age=RADAR_USABLE):
    """(stamp, sweep, "real-time" | "archive") of the newest complete lowest tilt with
    `moment`, or None.

    Real-time chunks first: the newest volume if its lowest tilt is in, else the one before.
    If the chunk feed has nothing current, the newest complete volume file."""
    now = now or datetime.now(UTC)
    base = settings.LEVEL2_CHUNKS_BASE
    for volume in l2_volumes(site, now, max_age):
        stamp = volume["stamp"]
        sweep = l2_cached_sweep(site, stamp, moment)
        if sweep is None:
            keys = sorted(volume["keys"], key=lambda k: k.rsplit("-", 2)[-2])
            chunks = (_archive_get(f"{base}/{k}", detail="Level II").content for k in keys)
            pending = f"radar:l2pending:{icao(site)}:{stamp}:{moment.strip()}:{len(keys)}"
            sweep = _l2_decode(site, stamp, moment, chunks, pending)
        if sweep is not None:
            return stamp, sweep, "real-time"
    return _l2_archive_latest(site, moment, now, max_age)


def _l2_archive_latest(site, moment, now, max_age=RADAR_USABLE):
    """The lowest tilt from the newest complete volume file (NOAA's Level II archive)."""
    base, radar = settings.LEVEL2_ARCHIVE_BASE, icao(site)

    def newest():
        keys = []
        for day in sorted({now.date(), (now - timedelta(hours=1)).date()}):
            listed, _ = _s3_list(base, f"{day:%Y/%m/%d}/{radar}/")
            keys += [k for k in listed if not k.endswith("_MDM")]
        return max(keys, key=lambda k: k.rsplit("/", 1)[-1]) if keys else None

    key = cached_json(f"radar:l2file:{radar}", 60, newest)
    if not key:
        return None
    name = key.rsplit("/", 1)[-1]  # KBMX20261207_002046_V06
    try:
        when = datetime.strptime(name[4:19], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    if now - when > max_age:
        return None
    stamp = when.strftime("%Y%m%d-%H%M%S")
    sweep = l2_cached_sweep(site, stamp, moment)
    if sweep is None:
        raw = [_archive_get(f"{base}/{key}", detail="Level II archive").content]
        sweep = _l2_decode(site, stamp, moment, raw, f"radar:l2pending:{radar}:{stamp}:file")
    return (stamp, sweep, "archive") if sweep is not None else None


L2_COLORMAPS = {"REF": "ref", "VEL": "vel", "RHO": "cc", "ZDR": "zdr"}


def l2_tile(site, stamp, moment, z, x, y, palette=None):
    """PNG of one map tile of a cached Level II sweep; None if the sweep isn't cached.
    palette: apps.alerts.palettes.Palette (default: the site default for the moment)."""
    from . import level3, palettes

    sweep = l2_cached_sweep(site, stamp, moment)
    if sweep is None:
        return None
    south, west, north, east = level3.tile_box(z, x, y)
    s_south, s_west, s_north, s_east = level3.bounds(sweep)
    if south > s_north or north < s_south or west > s_east or east < s_west:
        return EMPTY_TILE
    palette = palette or palettes.get(moment)
    return level3.render(sweep, palette.colormap, size=256, box=(south, west, north, east))


def _empty_tile():
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


EMPTY_TILE = _empty_tile()


# --- choosing a source ----------------------------------------------------------------


def _from_l2(product, site, moment, now, max_age, palette_id=None):
    from django.urls import reverse

    from . import palettes

    try:
        found = l2_latest(site, moment, now, max_age)
    except Exception as exc:  # noqa: BLE001  any failure here just means "try the next"
        logger.info("Level II %s %s unavailable: %s", site, moment, exc)
        return None
    if found is None:
        return None
    stamp, sweep, feed = found
    if now - sweep.scan_time > max_age:
        return None  # the newest complete tilt is from an older volume
    name = L2_MOMENT_NAMES[moment]
    if product == "N0S":
        name += " (storm-relative not available)"
    url = reverse("map-radar-l2-tile", args=[site, stamp, moment, 0, 0, 0])
    palette = palettes.get(moment, palette_id)
    url = url.rsplit("/0/0/0.png", 1)[0] + "/{z}/{x}/{y}.png" + palettes.url_param(palette)
    return {
        "kind": "tiles",
        "url": url,
        "maxNativeZoom": 12,
        "caption": f"{icao(site)} {name} {sweep.elevation:.1f}° "
        f"{_hhmmz(sweep.scan_time.isoformat().replace('+00:00', 'Z'))}",
        "sourceLabel": "Level II · NOAA "
        + ("real-time feed" if feed == "real-time" else "volume file (real-time feed down)"),
        "attribution": "Radar: NOAA NEXRAD Level II (Unidata / AWS)",
        "scale": palette.scale(),
        "palette": palette.id,
        "site": site,
        "source": "l2",
        "scan": sweep.scan_time.isoformat(timespec="seconds").replace("+00:00", "Z"),
    }


def _from_iem(product, site, now, max_age):
    base = settings.RADAR_TILE_BASE
    bucket = int(now.timestamp() // 300)
    attribution = "Radar: Iowa Environmental Mesonet / NWS NEXRAD"
    if site is None:
        if not _iem_mosaic_ok(now, max_age):
            return None
        return {
            "kind": "tiles",
            "url": f"{base}/nexrad-n0q-900913/{{z}}/{{x}}/{{y}}.png?t={bucket}",
            "caption": f"Radar mosaic, base reflectivity {_hhmmz(_mosaic_time())}",
            "sourceLabel": "Level III · Iowa Environmental Mesonet",
            "attribution": attribution,
            "source": "iem",
            "scan": _mosaic_time(),
        }
    scan = _iem_scan(site, product, now, max_age)
    if scan is None:
        return None
    name = MAP_PRODUCTS[product]["label"].lower().replace(" (single site)", "")
    return {
        "kind": "tiles",
        "url": f"{base}/ridge::{site}-{product}-0/{{z}}/{{x}}/{{y}}.png?t={bucket}",
        "caption": f"{icao(site)} {name} {_hhmmz(scan)}",
        "sourceLabel": "Level III · Iowa Environmental Mesonet",
        "attribution": attribution,
        "site": site,
        "source": "iem",
        "scan": scan,
    }


def _from_noaa_wms(product, site, now, max_age):
    noaa_product = "N0U" if product == "N0S" else product
    ws, layer = _noaa_workspace_layer(site, noaa_product)
    try:
        when = _noaa_time(ws, layer)
    except httpx.HTTPError:
        return None
    if not _fresh(when, now, max_age):
        return None
    if site is None:
        caption = f"Radar mosaic (MRMS), base reflectivity {_hhmmz(when)}"
        label = "MRMS · NOAA / NWS GeoServer"
    else:
        name = "base velocity" if noaa_product == "N0U" else "reflectivity"
        if product == "N0S":
            name += " (storm-relative not available)"
        caption = f"{icao(site)} {name} {_hhmmz(when)}"
        label = "Level III · NOAA / NWS GeoServer"
    return {
        "kind": "wms",
        "url": f"{settings.RADAR_NOAA_WMS_BASE}/{ws}/ows",
        "layers": layer,
        "time": when,
        "caption": caption,
        "sourceLabel": label,
        "attribution": NOAA_ATTRIBUTION,
        "site": site,
        "source": "noaa",
        "scan": when,
    }


def _from_level3_archive(product, site, now, max_age, palette_id=None):
    from django.urls import reverse

    from . import level3, palettes

    name = MAP_PRODUCTS[product]["label"].lower()
    try:
        key = latest_level3_key(site, product, now)
        if key is None:
            return None
        palette = palettes.get(palettes.PRODUCT_MOMENTS[product], palette_id)
        _png, meta = level3_png(key, palette)
    except (httpx.HTTPError, ValueError, level3.Level3Error) as exc:
        logger.warning("Level III %s %s unavailable: %s", site, product, exc)
        return None
    if not _fresh(meta["scan"], now, max_age):
        return None
    return {
        "kind": "image",
        "url": reverse("map-radar-image", args=[key]) + palettes.url_param(palette),
        "bounds": meta["bounds"],
        "caption": f"{icao(site)} {name} {_hhmmz(meta['scan'])}",
        "sourceLabel": "Level III · NOAA archive file",
        "attribution": "Radar: NOAA NEXRAD Level III (Unidata archive)",
        "scale": palette.scale(),
        "palette": palette.id,
        "site": site,
        "source": "noaa",
        "scan": meta["scan"],
    }


def _age_minutes(iso, now):
    try:
        when = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((now - when).total_seconds() // 60)


def map_radar(product, site=None, now=None, source="auto", palette=None):
    """What the live map should draw for a radar product: {kind, url, ...} or {error}.
    kind: "tiles" (XYZ url template), "wms" (url + layers + time) or "image" (url +
    bounds). The caption names the data's level and source, and says when the chosen
    source had nothing current. palette: a colour table id (apps.alerts.palettes) for the
    radar this site draws itself; tiles from other sources keep their own colours."""
    now = now or datetime.now(UTC)
    info = MAP_PRODUCTS.get(product)
    if info is None:
        return {"error": "Unknown radar product."}
    if source not in MAP_SOURCES:
        source = "auto"
    if info["site"]:
        site = valid_site(site)
        if site is None:
            return {"error": "Pick a radar site."}
    else:
        site = None
    order = list(SOURCE_ORDER[product])
    if source != "auto":
        order.sort(key=lambda pair: pair[0] != source)  # the chosen source first
    # A scan under RADAR_FRESH old from the first source that has one; failing that (e.g.
    # clear-air scans ~10 min apart), the first with one under RADAR_USABLE, its age shown.
    for max_age in (RADAR_FRESH, RADAR_USABLE):
        for name, method in order:
            if name == "l2":
                result = _from_l2(product, site, method, now, max_age, palette)
            elif method == "iem":
                result = _from_iem(product, site, now, max_age)
            elif method == "wms":
                result = _from_noaa_wms(product, site, now, max_age)
            else:
                result = _from_level3_archive(product, site, now, max_age, palette)
            if result is None:
                continue
            result["nextScan"], result["mode"] = next_scan(result, site, now)
            if product != "mosaic" and "palette" not in result:
                result["sourceLabel"] += " · its own colours"
            if source != "auto" and result["source"] != source:
                result["caption"] += f" — {MAP_SOURCES[source]} has nothing current"
            if max_age is RADAR_USABLE:
                age = _age_minutes(result.get("scan"), now)
                if age is not None:
                    result["caption"] += f" — {age} min old, no newer scan from any source"
                result["stale"] = True
            return result
    where = f" from {icao(site)}" if site else ""
    return {"error": f"No current {info['label'].lower()}{where} from any source just now."}
