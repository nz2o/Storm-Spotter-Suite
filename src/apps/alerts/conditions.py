"""Surface observations (FR-58) and river gauges (FR-59) for the map.

Observations: the latest from each ASOS/AWOS station inside the selected CWAs. Two sources,
chosen in Config -> Map -> Observations and gauges (owner preference: a preferred source and
a fallback, admin-selectable):
- "iem": the Iowa Environmental Mesonet's current conditions, one request per state
  (/api/1/currents.json?network=AL_ASOS), the default;
- "nws": api.weather.gov, the state's station list (kept a day) and then one request per
  station (/stations/<id>/observations/latest).
The fallback is used when the preferred source fails or finds no current observations.

Only when wanted (owner request 2026-12-12): neither is fetched unless someone has had its map
layer on in the last WANTED_FOR (the map marks it each time it loads the layer). The regular
poll then skips it; when someone turns a layer on and what's stored is older than the poll
interval, a fetch starts at once (wanted()/needs_fetch() below) and the map asks again a few
seconds later.

Gauges: every river gauge inside the selected CWAs from the National Water Prediction Service
(one request for the area: /gauges?bbox...), with observed and forecast stage and flood
category. Flood stages come from the gauge's own record (/gauges/<lid>), fetched when someone
opens it and kept for a day.
"""

import logging
from datetime import timedelta

import redis
from django.conf import settings
from django.contrib.gis.geos import Point
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core import status
from apps.core.cache import cached_json
from apps.core.models import SiteSetting

from .models import Office, RiverGauge, SurfaceObservation

logger = logging.getLogger(__name__)

SETTING_KEY = "map.surface_obs"
SOURCES = {"iem": "Iowa Environmental Mesonet (one request per state)",
           "nws": "api.weather.gov (one request per station)"}  # fmt: skip
DEFAULTS = {"primary": "iem", "fallback": "nws"}
OBS_MAX_AGE = timedelta(hours=2)  # older than this isn't current: not stored, not shown
OBS_DROP_AFTER = timedelta(hours=6)
GAUGE_DETAILS_FOR = timedelta(hours=24)

WANTED_FOR = 20 * 60  # seconds a layer counts as in use after the map last loaded it
KICK_EVERY = 60  # at most one on-demand fetch start per feed in this many seconds
FEED_TASKS = {
    "surface_obs": "apps.alerts.tasks.ingest_surface_obs",
    "river_gauges": "apps.alerts.tasks.ingest_river_gauges",
    "nwr": "apps.alerts.tasks.ingest_nwr",  # NOAA Weather Radio coverage (nwr.py)
}


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)


def mark_wanted(feed):
    """The map loaded this layer: keep fetching it for WANTED_FOR."""
    try:
        _redis().set(f"sss:wanted:{feed}", "1", ex=WANTED_FOR)
    except redis.RedisError:
        logger.warning("Could not mark %s as wanted", feed)


def is_wanted(feed):
    try:
        return bool(_redis().exists(f"sss:wanted:{feed}"))
    except redis.RedisError:
        return True  # can't tell: keep fetching as before


def _fetched(feed, now):
    try:
        _redis().set(f"sss:fetched:{feed}", now.timestamp(), ex=86400)
    except redis.RedisError:
        pass


def wanted(feed, now=None):
    """Called by the map's endpoint: mark the layer in use and, when what's stored is older
    than the feed's poll interval (or nothing's been fetched), start a fetch now. True when a
    fetch was started (the map asks again shortly)."""
    from apps.core import polling

    mark_wanted(feed)
    now = now or timezone.now()
    try:
        client = _redis()
        last = client.get(f"sss:fetched:{feed}")
        interval = polling.intervals().get(feed, 600)
        if last is not None and now.timestamp() - float(last) < interval:
            return False
        if not client.set(f"sss:kick:{feed}", "1", nx=True, ex=KICK_EVERY):
            return True  # one was started moments ago
    except redis.RedisError:
        return False
    start_fetch(feed)
    return True


def start_fetch(feed):
    """Queue the feed's fetch on the worker now."""
    from celery import current_app

    current_app.send_task(FEED_TASKS[feed])


# Flood categories (NWPS) -> (label, colour, drawn size). Colours as the NWS uses them.
CATEGORIES = {
    "major": ("Major flooding", "#cc33ff", 3),
    "moderate": ("Moderate flooding", "#ff0000", 3),
    "minor": ("Minor flooding", "#ff9900", 3),
    "action": ("Near flood stage (action)", "#ffff00", 2),
    "no_flooding": ("No flooding", "#00e000", 1),
    "low_threshold": ("Below low-water threshold", "#a16207", 1),
    "not_defined": ("No flood stage defined", "#9ca3af", 0),
    "obs_not_current": ("Observation not current", "#6b7280", 0),
    "fcst_not_current": ("Forecast not current", "#6b7280", 0),
    "out_of_service": ("Out of service", "#4b5563", 0),
}
FLOODING = ("action", "minor", "moderate", "major")


def config():
    row = SiteSetting.objects.filter(key=SETTING_KEY).first()
    value = row.value if row and isinstance(row.value, dict) else {}
    out = dict(DEFAULTS)
    if value.get("primary") in SOURCES:
        out["primary"] = value["primary"]
    if value.get("fallback") in set(SOURCES) | {""}:
        out["fallback"] = value["fallback"]
    if out["fallback"] == out["primary"]:
        out["fallback"] = ""
    return out


def save_config(primary, fallback, by=None):
    SiteSetting.objects.update_or_create(
        key=SETTING_KEY, defaults={"value": {"primary": primary, "fallback": fallback},
                                   "updated_by": by},
    )  # fmt: skip
    return config()


def area():
    """The selected CWAs' boundaries as one shape (None if none have one)."""
    shape = None
    for office in Office.objects.filter(is_selected=True).exclude(boundary__isnull=True):
        shape = office.boundary if shape is None else shape.union(office.boundary)
    return shape


def _states():
    states = set()
    for office in Office.objects.filter(is_selected=True):
        states.update(s.upper() for s in office.states)
    return sorted(states)


# --- observations -------------------------------------------------------------------------


def _num(value, digits=None):
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return round(value, digits) if digits is not None else value


def _int(value):
    value = _num(value)
    return None if value is None else int(round(value))


def _c_to_f(c):
    return None if c is None else round(c * 9 / 5 + 32, 1)


def _wx(codes):
    """IEM's present weather: a list or a comma-separated string -> "-RA BR"."""
    if isinstance(codes, list):
        return " ".join(str(c) for c in codes)[:60]
    return " ".join(str(codes or "").replace(",", " ").split())[:60]


def _iem_rows(client, state):
    data = client.get_json("/api/1/currents.json", params={"network": f"{state}_ASOS"})
    out = []
    for row in data.get("data", []):
        when = parse_datetime(row.get("utc_valid") or "")
        lat, lon = _num(row.get("lat")), _num(row.get("lon"))
        if when is None or lat is None or lon is None:
            continue
        sky = " ".join(
            f"{row.get(f'skyc{i}')}{int(row[f'skyl{i}'] // 100):03d}"
            if row.get(f"skyl{i}") is not None
            else str(row.get(f"skyc{i}"))
            for i in range(1, 5)
            if row.get(f"skyc{i}")
        )
        out.append(
            {
                "station": str(row.get("station", ""))[:10],
                "name": str(row.get("name") or "")[:100],
                "location": Point(lon, lat, srid=4326),
                "observed_at": when,
                "temp_f": _num(row.get("tmpf"), 1),
                "dewpoint_f": _num(row.get("dwpf"), 1),
                "wind_dir": _int(row.get("drct")),
                "wind_kt": _int(row.get("sknt")),
                "gust_kt": _int(row.get("gust")),
                "visibility_mi": _num(row.get("vsby"), 2),
                "sky": sky[:60],
                "weather": _wx(row.get("wxcodes")),
                "raw": str(row.get("raw") or "")[:400],
            }
        )
    return out


def _nws_stations(client, state):
    """ASOS/AWOS stations in a state from api.weather.gov (4-letter K/P/T ids), kept a day."""

    def produce():
        stations, path, params = [], "/stations", {"state": state, "limit": 500}
        for _ in range(10):
            data = client.get_json(path, params=params)
            for f in data.get("features", []):
                ident = f["properties"].get("stationIdentifier", "")
                if len(ident) == 4 and ident[0] in "KPT" and f.get("geometry"):
                    lon, lat = f["geometry"]["coordinates"][:2]
                    stations.append([ident, f["properties"].get("name", ""), lon, lat])
            nxt = (data.get("pagination") or {}).get("next")
            if not nxt or not data.get("features"):
                break
            path, params = nxt.replace(client.base_url, ""), None
        return stations

    return cached_json(f"nws:stations:{state}", 86400, produce) or []


def _reader(props):
    """api.weather.gov's {"value": ..., "unitCode": ...} fields, by name."""
    return lambda key: (props.get(key) or {}).get("value")


def _kmh_to_kt(value):
    return None if value is None else int(round(value / 1.852))


def _nws_rows(client, state, shape):
    out = []
    for ident, name, lon, lat in _nws_stations(client, state):
        point = Point(lon, lat, srid=4326)
        if shape is not None and not shape.contains(point):
            continue
        data = client.get_json(f"/stations/{ident}/observations/latest")
        p = (data or {}).get("properties") or {}
        when = parse_datetime(p.get("timestamp") or "")
        if when is None:
            continue
        value = _reader(p)
        vis = value("visibility")
        out.append(
            {
                "station": ident[1:] if ident.startswith("K") else ident,
                "name": name[:100],
                "location": point,
                "observed_at": when,
                "temp_f": _c_to_f(value("temperature")),
                "dewpoint_f": _c_to_f(value("dewpoint")),
                "wind_dir": _int(value("windDirection")),
                "wind_kt": _kmh_to_kt(value("windSpeed")),
                "gust_kt": _kmh_to_kt(value("windGust")),
                "visibility_mi": None if vis is None else round(vis / 1609.344, 2),
                "sky": " ".join(
                    f"{c.get('amount', '')}{int((c.get('base') or {}).get('value') / 30.48):03d}"
                    if (c.get("base") or {}).get("value") is not None
                    else c.get("amount", "")
                    for c in p.get("cloudLayers") or []
                )[:60],
                "weather": _wx([w.get("rawString", "") for w in p.get("presentWeather") or []]),
                "raw": (p.get("rawMessage") or "")[:400],
            }
        )
    return out


def _fetch_obs(source, shape, now):
    """Current rows inside the area from one source (raises on failure)."""
    from .nws import IemClient, NWSClient

    client = IemClient() if source == "iem" else NWSClient()
    rows = []
    for state in _states():
        found = _iem_rows(client, state) if source == "iem" else _nws_rows(client, state, shape)
        rows.extend(r for r in found if now - r["observed_at"] <= OBS_MAX_AGE)
    if shape is not None:
        rows = [r for r in rows if shape.contains(r["location"])]
    return rows


def ingest_observations(now=None):
    """Refresh the stored observations; returns how many stations were updated."""
    now = now or timezone.now()
    if not is_wanted("surface_obs"):
        status.set_feed("surface_obs", True, "Idle: no one has the layer on", now=now)
        return 0
    _fetched("surface_obs", now)
    shape = area()
    if shape is None:
        status.set_feed("surface_obs", True, "No selected CWA has a boundary yet", now=now)
        return 0
    cfg = config()
    rows, used, problems = [], "", []
    for source in [cfg["primary"], cfg["fallback"]]:
        if not source:
            continue
        try:
            rows = _fetch_obs(source, shape, now)
        except Exception as exc:  # noqa: BLE001  try the fallback
            logger.warning("Surface observations from %s failed: %s", source, exc)
            problems.append(f"{source}: {str(exc)[:120]}")
            continue
        if rows:
            used = source
            break
        problems.append(f"{source}: no current observations")
    for row in rows:
        station = row.pop("station")
        SurfaceObservation.objects.update_or_create(
            station=station, defaults={**row, "source": used, "fetched_at": now}
        )
    SurfaceObservation.objects.filter(observed_at__lt=now - OBS_DROP_AFTER).delete()
    if rows:
        note = f"{len(rows)} stations from {used}"
        if problems:
            note += f" (fallback; {'; '.join(problems)})"
        status.set_feed("surface_obs", True, note, now=now)
    else:
        status.set_feed("surface_obs", False, "; ".join(problems) or "Nothing found", now=now)
    return len(rows)


def current_observations(now=None):
    now = now or timezone.now()
    return SurfaceObservation.objects.filter(observed_at__gte=now - OBS_MAX_AGE).order_by("station")


# --- river gauges ---------------------------------------------------------------------------


def _stage(part):
    """A stage reading, or None for a missing one (the API uses -999 / -9999)."""
    value = _num(part.get("primary"))
    return None if value is None or value <= -999 else value


def _when(text):
    """A reading's time, or None. A gauge with no reading has "0001-01-01T00:00:00Z" (year
    1): stored as is, it crashed the gauge pop-up (to local time it falls before year 1) and
    showed as a nonsense date on the map."""
    when = parse_datetime(text or "")
    return when if when is not None and when.year >= 1971 else None


def _gauge_fields(g, now):
    obs = (g.get("status") or {}).get("observed") or {}
    fcst = (g.get("status") or {}).get("forecast") or {}
    flow = _num(obs.get("secondary"))
    return {
        "name": str(g.get("name") or "")[:200],
        "wfo": str((g.get("wfo") or {}).get("abbreviation") or "")[:4],
        "location": Point(float(g["longitude"]), float(g["latitude"]), srid=4326),
        "stage_unit": str(obs.get("primaryUnit") or fcst.get("primaryUnit") or "")[:8],
        "flow_unit": str(obs.get("secondaryUnit") or "")[:8],
        "observed_stage": _stage(obs),
        "observed_flow": None if flow is None or flow <= -999 else flow,
        "observed_at": _when(obs.get("validTime")),
        "observed_category": str(obs.get("floodCategory") or "")[:20],
        "forecast_stage": _stage(fcst),
        "forecast_at": _when(fcst.get("validTime")),
        "forecast_category": str(fcst.get("floodCategory") or "")[:20],
        "fetched_at": now,
    }


def ingest_gauges(now=None):
    """Refresh the river gauges in the selected CWAs; returns how many."""
    from .nws import NwpsClient

    now = now or timezone.now()
    if not is_wanted("river_gauges"):
        status.set_feed("river_gauges", True, "Idle: no one has the layer on", now=now)
        return 0
    _fetched("river_gauges", now)
    shape = area()
    if shape is None:
        status.set_feed("river_gauges", True, "No selected CWA has a boundary yet", now=now)
        return 0
    west, south, east, north = shape.extent
    try:
        data = NwpsClient().get_json(
            "/gauges",
            params={"bbox.xmin": round(west, 4), "bbox.ymin": round(south, 4),
                    "bbox.xmax": round(east, 4), "bbox.ymax": round(north, 4),
                    "srid": "EPSG_4326"},
        )  # fmt: skip
    except Exception as exc:  # noqa: BLE001
        logger.warning("River gauges failed: %s", exc)
        status.set_feed("river_gauges", False, str(exc)[:200], now=now)
        return 0
    seen = []
    for g in data.get("gauges", []):
        try:
            fields = _gauge_fields(g, now)
        except (KeyError, TypeError, ValueError):
            continue
        if not shape.contains(fields["location"]):
            continue
        lid = str(g.get("lid") or "")[:8]
        if not lid:
            continue
        RiverGauge.objects.update_or_create(lid=lid, defaults=fields)
        seen.append(lid)
    if seen:
        RiverGauge.objects.exclude(lid__in=seen).delete()
    flooding = RiverGauge.objects.filter(
        Q(observed_category__in=FLOODING) | Q(forecast_category__in=FLOODING)
    ).count()
    status.set_feed(
        "river_gauges", True, f"{len(seen)} gauges, {flooding} at or above action stage", now=now
    )
    return len(seen)


def gauge_details(gauge, now=None):
    """Fill in the gauge's flood stages from its own record when older than a day."""
    from .nws import NwpsClient

    now = now or timezone.now()
    if gauge.details_at and now - gauge.details_at < GAUGE_DETAILS_FOR:
        return gauge
    try:
        data = NwpsClient().get_json(f"/gauges/{gauge.lid}")
    except Exception as exc:  # noqa: BLE001  the popup works without them
        logger.warning("Gauge %s details failed: %s", gauge.lid, exc)
        return gauge
    stages = {}
    for key, item in ((data.get("flood") or {}).get("categories") or {}).items():
        value = _num((item or {}).get("stage"))
        if key in FLOODING and value is not None and value > -999:
            stages[key] = value
    gauge.flood_stages, gauge.details_at = stages, now
    gauge.save(update_fields=["flood_stages", "details_at"])
    return gauge


def category(code):
    return CATEGORIES.get(code, (code.replace("_", " ").capitalize() or "Unknown", "#6b7280", 0))


def hydrograph_url(gauge):
    return f"{settings.NWPS_WEB_BASE}/resources/hydrographs/{gauge.lid.lower()}_hg.png"


def gauge_page_url(gauge):
    return f"{settings.NWPS_WEB_BASE}/gauges/{gauge.lid}"
