"""Human-readable links for an alert: NWS's own hazard page and IEM's archive.

- NWS: forecast.weather.gov/showsigwx.php lists the full text of every active hazard at a
  location. It needs a matching forecast-zone + county pair (zone alone shows nothing), so
  we ask /points for the pair at a point inside the alert area. Live hazards only: after
  the alert ends the page no longer lists it.
- IEM text product: permanent archive of the exact NWS product, keyed by its WMO header
  and AWIPS id, which every CAP alert carries (VTEC or not, e.g. Special Weather
  Statements).
- IEM event page: VTEC events only (see vtec.Vtec.iem_url).
- IEM Cow: IEM's storm-based warning verification (warnings against storm reports) for the
  office and the warning's hours. Only the warning types Cow verifies (COW_PHENOMENA).
"""

import json
import logging
from datetime import UTC, timedelta
from urllib.parse import urlencode

import redis
from django.conf import settings

from .nws import NWSError

logger = logging.getLogger(__name__)

_POINTS_CACHE = "sss:nws:points"


def iem_product_url(version):
    """IEM permalink for the NWS text product behind a CAP alert version, or None.

    The WMO header ("WWUS84 KBMX 292233") carries day/hour/minute in UTC; year and month
    come from the alert's sent time, adjusting when the header falls on the previous or next
    UTC day (e.g. issued 23:59Z, sent 00:00Z).
    """
    params = (version.raw or {}).get("properties", {}).get("parameters", {})
    wmo = (params.get("WMOidentifier") or [""])[0].split()
    awips = (params.get("AWIPSidentifier") or [""])[0]
    if len(wmo) != 3 or not awips or len(wmo[2]) != 6 or not wmo[2].isdigit():
        return None
    ttaaii, cccc, ddhhmm = wmo
    day, hour, minute = int(ddhhmm[:2]), int(ddhhmm[2:4]), int(ddhhmm[4:6])
    sent = version.sent_at.astimezone(UTC)
    issued = sent.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day != sent.day:
        issued += timedelta(days=-1 if day > sent.day else 1)
    return (
        f"https://mesonet.agron.iastate.edu/p.php?pid={issued:%Y%m%d%H%M}-{cccc}-{ttaaii}-{awips}"
    )


COW_PHENOMENA = {"TO", "SV", "FF", "MA", "DS"}  # the storm-based warnings IEM Cow verifies


def iem_cow_url(primary, issued, ends):
    """IEM Cow for this warning's office and hours (UTC, whole hours around it), or None.

    primary: the alert's main Vtec; issued / ends: when it starts and ends, used where the
    VTEC itself leaves them out.
    """
    if not primary or primary.significance != "W" or primary.phenomenon not in COW_PHENOMENA:
        return None
    begin = primary.begins or issued
    end = primary.ends or ends
    if begin is None:
        return None
    begin = begin.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    end = (end or begin).astimezone(UTC)
    end = end.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    if end <= begin:
        end = begin + timedelta(hours=1)
    params = {"wfo": primary.wfo}
    for prefix, when in (("s", begin), ("e", end)):
        params |= {f"{prefix}year": when.year, f"{prefix}month": when.month,
                   f"{prefix}day": when.day, f"{prefix}hour": when.hour}  # fmt: skip
    return "https://mesonet.agron.iastate.edu/cow/?" + urlencode(params)


def nws_hazards_url(geom, client):
    """forecast.weather.gov hazard page for a point inside the alert area, or None."""
    if geom is None:
        return None
    point = geom.point_on_surface
    key = f"{point.y:.3f},{point.x:.3f}"
    cache = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)
    cached = cache.hget(_POINTS_CACHE, key)
    if cached:
        found = json.loads(cached)
    else:
        try:
            props = client.get_json(f"/points/{point.y:.4f},{point.x:.4f}").get("properties", {})
        except NWSError as exc:
            logger.info("No NWS point for %s: %s", key, exc)
            return None
        found = {
            "zone": (props.get("forecastZone") or "").rsplit("/", 1)[-1],
            "county": (props.get("county") or "").rsplit("/", 1)[-1],
            "place": (props.get("relativeLocation") or {}).get("properties", {}).get("city", ""),
        }
        cache.hset(_POINTS_CACHE, key, json.dumps(found))
    if not found["zone"] or not found["county"]:
        return None
    query = {"warnzone": found["zone"], "warncounty": found["county"]}
    if found["place"]:
        query["local_place1"] = found["place"]
    return f"https://forecast.weather.gov/showsigwx.php?{urlencode(query)}"


def google_maps_url(lat, lon):
    """Google Maps at a point (opens the app on phones)."""
    return f"https://www.google.com/maps/search/?api=1&query={lat:.5f},{lon:.5f}"
