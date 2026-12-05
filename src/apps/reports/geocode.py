"""Turn a typed report location (cross streets or a landmark, with city and state) into an
approximate map point.

Providers, in the order set in Config → Reports:
- US Census Geocoder (one-line address): good for street addresses, weak on landmarks.
- OpenStreetMap Nominatim: landmarks and places; its usage policy asks for an identifying
  User-Agent and at most 1 request a second, which a Redis lock enforces here.

Neither handles every intersection. If nothing matches, the report keeps its typed text and
simply isn't drawn on the map; there's deliberately no fallback to the city centre.
"""

import logging
import time

import httpx
import redis
from django.conf import settings
from django.contrib.gis.geos import Point

from apps.core import upstream

from . import config

logger = logging.getLogger(__name__)
TIMEOUT = 10


def _user_agent():
    return f"storm-spotter-suite/0.1 (+{settings.PUBLIC_BASE_URL})"


def _get(url, params):
    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise httpx.HTTPError(f"{host} is cooling down after a rate limit")
    try:
        response = httpx.get(
            url, params=params, headers={"User-Agent": _user_agent()}, timeout=TIMEOUT
        )
    except httpx.TransportError:
        upstream.record(host, "timeout", detail="geocode")
        raise
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail="geocode",
    )
    response.raise_for_status()
    return response.json()


def census(query):
    data = _get(
        f"{settings.GEOCODER_CENSUS_URL}/geocoder/locations/onelineaddress",
        {"address": query, "benchmark": "Public_AR_Current", "format": "json"},
    )
    matches = (data.get("result") or {}).get("addressMatches") or []
    if not matches:
        return None
    coords = matches[0]["coordinates"]
    return float(coords["y"]), float(coords["x"])


def _nominatim_turn():
    """Wait for our turn: at most one Nominatim request per second across all workers."""
    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3)
        for _ in range(30):
            if client.set("sss:geocode:nominatim", "1", nx=True, px=1100):
                return
            time.sleep(0.2)
    except redis.RedisError:
        time.sleep(1.1)


def nominatim(query):
    _nominatim_turn()
    data = _get(
        f"{settings.GEOCODER_NOMINATIM_URL}/search",
        {"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "us"},
    )
    if not data:
        return None
    return float(data[0]["lat"]), float(data[0]["lon"])


PROVIDERS = {"census": census, "nominatim": nominatim}


def queries(report):
    where = f"{report.location_city}, {report.location_state}"
    if report.location_mode == "cross_streets":
        one, two = report.location_street1, report.location_street2
        return [f"{one} & {two}, {where}", f"{one} and {two}, {where}"]
    return [f"{report.location_landmark}, {where}"]


def locate(report):
    """(lat, lon, provider) or None."""
    return lookup(queries(report))


def lookup(query_list, remember=True):
    """Try each query with each configured geocoder in order: (lat, lon, provider) or None.
    Also used for net check-in locations. Places already looked up (or pinned on a map) come
    from core_place without asking a geocoder; new finds are stored there."""
    from apps.core import places

    for query in query_list if remember else ():
        known = places.find(query)
        if known:
            return (*known, "saved")
    for name in config.geocoders():
        provider = PROVIDERS[name]
        for query in query_list:
            try:
                found = provider(query)
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.info("Geocoder %s failed for %r: %s", name, query, exc)
                break  # this provider is down or erroring: try the next one
            if found:
                if remember:  # a person's home or work address stays out of the shared cache
                    places.remember(query, found[0], found[1], provider=name)
                return (*found, name)
    return None


def geocode_report(report):
    """Set the report's point from its text, if a geocoder finds it. Returns the status."""
    if report.location_mode not in ("cross_streets", "landmark") or report.location is not None:
        return report.geocode_status
    if not config.geocoders():
        report.geocode_status = "off"
        report.save(update_fields=["geocode_status", "modified_at"])
        return "off"
    found = locate(report)
    if found:
        lat, lon, _provider = found
        report.location = Point(lon, lat, srid=4326)
        report.location_source = "geocoded"
        report.location_approximate = True
        report.geocode_status = "found"
    else:
        report.geocode_status = "not_found"
    report.save(
        update_fields=[
            "location",
            "location_source",
            "location_approximate",
            "geocode_status",
            "modified_at",
        ]
    )
    return report.geocode_status
