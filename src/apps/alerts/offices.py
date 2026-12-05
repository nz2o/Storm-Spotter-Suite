"""NWS offices (CWAs) and the zone-shape cache."""

import json
import logging

from django.contrib.gis.db.models import Union
from django.contrib.gis.geos import GEOSGeometry, MultiPolygon
from django.db import transaction
from django.utils import timezone

from .models import Office, Zone
from .nws import NWSError

logger = logging.getLogger(__name__)

_ZONE_KINDS = {
    "responsibleCounties": Zone.ZoneType.COUNTY,
    "responsibleForecastZones": Zone.ZoneType.FORECAST,
    "responsibleFireZones": Zone.ZoneType.FIRE,
}


class OfficeNotFound(Exception):
    pass


def to_multipolygon(geometry):
    """GeoJSON dict or GEOSGeometry -> MultiPolygon (SRID 4326), or None."""
    if geometry is None:
        return None
    geom = geometry if isinstance(geometry, GEOSGeometry) else GEOSGeometry(json.dumps(geometry))
    geom.srid = 4326
    if geom.geom_type == "Polygon":
        geom = MultiPolygon(geom, srid=4326)
    return geom if geom.geom_type == "MultiPolygon" else None


@transaction.atomic
def add_office(code, client):
    """Create or refresh an office from /offices/{code}, with its zone list (no shapes yet)."""
    code = code.strip().upper()
    try:
        data = client.get_json(f"/offices/{code}")
    except NWSError as exc:
        raise OfficeNotFound(f"NWS has no office {code!r} ({exc})") from exc

    zones = []
    for field, kind in _ZONE_KINDS.items():
        for url in data.get(field, []):
            ugc = url.rstrip("/").rsplit("/", 1)[-1]
            zones.append(Zone(ugc=ugc, zone_type=kind, state=ugc[:2], cwa=code))
    # States come from the counties the office is responsible for (a CWA can span states);
    # fall back to the office's own address state.
    states = sorted({z.state for z in zones if z.zone_type == Zone.ZoneType.COUNTY})
    if not states and data.get("address", {}).get("addressRegion"):
        states = [data["address"]["addressRegion"]]

    office, _ = Office.objects.update_or_create(
        code=code, defaults={"name": data.get("name", code), "states": states, "is_listed": True}
    )
    Zone.objects.bulk_create(zones, ignore_conflicts=True)
    return office


def _zone_paths(ugc):
    if len(ugc) == 6 and ugc[2] == "C":
        return [f"/zones/county/{ugc}"]
    return [
        f"/zones/{kind}/{ugc}" for kind in ("forecast", "fire", "marine", "coastal", "offshore")
    ]


def ensure_zone_geometries(ugcs, client):
    """Fetch and cache shapes for zones that don't have one yet. Failures are logged."""
    have = set(Zone.objects.filter(ugc__in=ugcs, geom__isnull=False).values_list("ugc", flat=True))
    for ugc in sorted(set(ugcs) - have):
        for path in _zone_paths(ugc):
            try:
                data = client.get_json(path)
            except NWSError:
                continue
            props = data.get("properties", {})
            cwa = props.get("cwa") or [""]
            Zone.objects.update_or_create(
                ugc=ugc,
                defaults={
                    "name": props.get("name", ""),
                    "zone_type": props.get("type", "forecast")
                    if props.get("type") in Zone.ZoneType.values
                    else Zone.ZoneType.FORECAST,
                    "state": props.get("state") or ugc[:2],
                    "cwa": (cwa[0] if isinstance(cwa, list) else cwa)[:4],
                    "geom": to_multipolygon(data.get("geometry")),
                    "fetched_at": timezone.now(),
                },
            )
            break
        else:
            logger.warning("No zone shape found for %s", ugc)


def zones_union(ugcs):
    """Union of cached zone shapes as a MultiPolygon, or None."""
    if not ugcs:
        return None
    merged = Zone.objects.filter(ugc__in=ugcs, geom__isnull=False).aggregate(u=Union("geom"))["u"]
    return to_multipolygon(merged)
