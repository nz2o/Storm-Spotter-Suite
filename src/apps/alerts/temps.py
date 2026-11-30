"""City temperatures for extreme heat/cold alerts (Slack map labels and post text).

For each major city in the alert area (airport ASOS stations listed for the alert's zones,
inside or just outside the area), report the latest observation (temperature plus heat
index or wind chill) and the forecast high (heat) or low (cold). All °F.
"""

import logging
import re
from datetime import UTC, datetime, timedelta

from django.contrib.gis.geos import Point

from apps.core.cache import cached_json

from .nws import NWSError

logger = logging.getLogger(__name__)

HEAT_EVENTS = {
    "extreme heat warning", "extreme heat watch", "heat advisory",
    "excessive heat warning", "excessive heat watch",
}  # fmt: skip
COLD_EVENTS = {
    "extreme cold warning", "extreme cold watch", "cold weather advisory",
    "wind chill warning", "wind chill watch", "wind chill advisory",
    "freeze warning", "freeze watch", "hard freeze warning", "hard freeze watch",
    "frost advisory",
}  # fmt: skip
MAX_CITIES = 6
MAX_ZONES = 12
NEAR_DEGREES = 0.15  # ~15 km
STALE_AFTER = timedelta(hours=2)
_AIRPORT = re.compile(r"^K[A-Z0-9]{3}$")


def map_mode(event):
    """'auto' | 'heat' | 'cold' | 'plain' for an EventType (its admin-editable map_mode), or
    for a bare event name (fallback: the built-in heat/cold lists, else 'auto')."""
    mode = getattr(event, "map_mode", None)
    if mode:
        return mode
    name = (getattr(event, "name", event) or "").lower()
    if name in HEAT_EVENTS:
        return "heat"
    if name in COLD_EVENTS:
        return "cold"
    return "auto"


def kind(event):
    """'heat' / 'cold' if the event's map shows city temperatures, else None."""
    mode = map_mode(event)
    return mode if mode in ("heat", "cold") else None


def c_to_f(celsius):
    return None if celsius is None else round(celsius * 9 / 5 + 32)


def _zone_stations(ugc, client):
    def produce():
        kind_ = "county" if len(ugc) == 6 and ugc[2] == "C" else "forecast"
        try:
            features = client.get_json(f"/zones/{kind_}/{ugc}/stations").get("features", [])
        except NWSError:
            return []
        return [
            {
                "id": f["properties"]["stationIdentifier"],
                "name": f["properties"].get("name", ""),
                "lon": f["geometry"]["coordinates"][0],
                "lat": f["geometry"]["coordinates"][1],
            }
            for f in features
            if f.get("geometry")
        ]

    return cached_json(f"temps:zone-stations:{ugc}", 86400, produce) or []


_AIRPORT_WORDS = re.compile(
    r"\s+(?:(?:Regional|International|Intl|Municipal|County|Metro|Executive|Memorial|Downtown)"
    r"\s+)*(?:Airport|Airfield|Field|Arpt)\b.*$",
    re.I,
)


def city_name(station_name):
    """'Birmingham, Birmingham International Airport' -> 'Birmingham';
    'Tuscaloosa Regional Airport' -> 'Tuscaloosa'."""
    name = (station_name or "").split(",")[0].strip()
    return _AIRPORT_WORDS.sub("", name).strip() or name


def candidate_cities(geom, zones, client):
    """Airport stations in/near the area, one per city, spread out, at most MAX_CITIES."""
    near = geom.buffer(NEAR_DEGREES)
    by_city = {}
    for ugc in list(zones)[:MAX_ZONES]:
        for station in _zone_stations(ugc, client):
            if not _AIRPORT.match(station["id"]):
                continue
            if not near.contains(Point(station["lon"], station["lat"], srid=4326)):
                continue
            city = city_name(station["name"]) or station["id"]
            by_city.setdefault(city, {**station, "city": city})
    candidates = list(by_city.values())
    if len(candidates) <= MAX_CITIES:
        return candidates
    # Greedy farthest-point selection so the labels spread across the area.
    start = geom.point_on_surface
    chosen = [min(candidates, key=lambda s: Point(s["lon"], s["lat"]).distance(start))]
    while len(chosen) < MAX_CITIES:
        rest = [c for c in candidates if c not in chosen]
        chosen.append(
            max(
                rest,
                key=lambda c: min(
                    Point(c["lon"], c["lat"]).distance(Point(x["lon"], x["lat"])) for x in chosen
                ),
            )
        )
    return chosen


def _observation(station_id, client):
    def produce():
        try:
            return client.get_json(f"/stations/{station_id}/observations/latest").get(
                "properties", {}
            )
        except NWSError:
            return None

    return cached_json(f"temps:obs:{station_id}", 600, produce)


def _forecast_periods(lon, lat, client):
    def produce():
        try:
            points = client.get_json(f"/points/{lat:.4f},{lon:.4f}").get("properties", {})
            url = points.get("forecast", "")
            path = url.split("api.weather.gov", 1)[-1] if url else ""
            if not path:
                return None
            return client.get_json(path).get("properties", {}).get("periods", [])
        except NWSError:
            return None

    return cached_json(f"temps:forecast:{lat:.2f},{lon:.2f}", 1800, produce)


def forecast_extreme(periods, heat):
    """Next daytime high (heat) or next nighttime low (cold), in °F, or None."""
    for period in periods or []:
        if bool(period.get("isDaytime")) == heat:
            value = period.get("temperature")
            if value is None:
                return None
            return value if period.get("temperatureUnit", "F") == "F" else c_to_f(value)
    return None


def city_temperatures(event, geom, zones, client, now=None):
    """[{city, lon, lat, now_f, index_f, forecast_f, observed_at}] for heat/cold alerts.
    event: EventType (uses its map_mode) or an event name."""
    heat_or_cold = kind(event)
    if not heat_or_cold or geom is None:
        return []
    heat = heat_or_cold == "heat"
    now = now or datetime.now(UTC)
    results = []
    for city in candidate_cities(geom, zones, client):
        obs = _observation(city["id"], client) or {}
        observed_at = obs.get("timestamp")
        fresh = False
        if observed_at:
            try:
                fresh = now - datetime.fromisoformat(observed_at) <= STALE_AFTER
            except ValueError:
                fresh = False
        index_field = "heatIndex" if heat else "windChill"
        now_f = c_to_f((obs.get("temperature") or {}).get("value")) if fresh else None
        index_f = c_to_f((obs.get(index_field) or {}).get("value")) if fresh else None
        forecast_f = forecast_extreme(_forecast_periods(city["lon"], city["lat"], client), heat)
        if now_f is None and forecast_f is None:
            continue
        results.append(
            {
                "city": city["city"],
                "lon": city["lon"],
                "lat": city["lat"],
                "now_f": now_f,
                "index_f": index_f,
                "forecast_f": forecast_f,
                "observed_at": observed_at if fresh else None,
                "kind": heat_or_cold,
            }
        )
    return results


def label(entry):
    """Short map label, e.g. 'Birmingham 98°F · HI 107 · High 101'."""
    values = []
    if entry["now_f"] is not None:
        values.append(f"{entry['now_f']}°F")
    if entry["index_f"] is not None and entry["index_f"] != entry["now_f"]:
        values.append(f"{'HI' if entry['kind'] == 'heat' else 'WC'} {entry['index_f']}")
    if entry["forecast_f"] is not None:
        values.append(f"{'High' if entry['kind'] == 'heat' else 'Low'} {entry['forecast_f']}")
    return f"{entry['city']} {' · '.join(values)}".strip()
