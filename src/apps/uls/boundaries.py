"""County and ZIP code boundaries for the operators map layer's shaded areas (owner request
2026-12-17): zoomed out, operators are counted per county, then per ZIP code, each shaded by
its count, instead of single markers.

- Boundaries: the Census Bureau's generalized (1:500,000) files, public domain. Counties
  (cb_<year>_us_county_500k, about 12 MB, ~3,200) and ZIP Code Tabulation Areas
  (cb_2020_us_zcta520_500k, about 67 MB, ~33,800; published for census years only).
  They're NAD83, which is within a metre or so of WGS84, so no reprojection. Loaded from
  Config (a background job), stored lightly simplified, plus a coarser copy for zoomed-out
  views.
- Each licence's location is given its county and ZIP area (area_county, area_zip) after
  every geocoding run and fix: point in polygon, done in the database for those whose
  location changed. Counting is then a GROUP BY on those columns, cached until they change.
"""

import json
import logging
import tempfile

import httpx
from django.conf import settings
from django.contrib.gis.gdal import DataSource
from django.contrib.gis.geos import GEOSGeometry, MultiPolygon
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Count

from .models import Area, License

logger = logging.getLogger(__name__)

SIMPLIFY = {"county": 0.0005, "zip": 0.0005}  # degrees: about 50 m
COARSE = {"county": 0.01, "zip": 0.003}  # about 1 km and 300 m
MAX_BYTES = 200 * 1024 * 1024
VERSION_KEY = "uls:areas:version"
COUNT_SECONDS = 600


class BoundaryError(Exception):
    pass


def urls():
    return {"county": settings.ULS_COUNTY_URL, "zip": settings.ULS_ZCTA_URL}


def loaded():
    """{"county": n, "zip": n} boundaries held."""
    counts = dict.fromkeys(("county", "zip"), 0)
    for kind, n in Area.objects.values_list("kind").annotate(n=Count("id")):
        counts[kind] = n
    return counts


def ready():
    held = loaded()
    return held["county"] > 0 and held["zip"] > 0


def _download(url):
    out = tempfile.NamedTemporaryFile(prefix="uls-areas-", suffix=".zip")
    size = 0
    try:
        with httpx.stream(
            "GET", url, timeout=httpx.Timeout(60, read=300), follow_redirects=True,
            headers={"User-Agent": f"storm-spotter-suite (+{settings.PUBLIC_BASE_URL})"},
        ) as response:  # fmt: skip
            response.raise_for_status()
            for chunk in response.iter_bytes(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise BoundaryError("The boundary file is far larger than expected.")
                out.write(chunk)
    except httpx.HTTPError as exc:
        out.close()
        raise BoundaryError(
            f"Couldn't download {url.rsplit('/', 1)[-1]} ({type(exc).__name__})."
        ) from exc
    out.flush()
    return out


def features(path, kind):
    """(code, name, state, MultiPolygon) for each boundary in an OGR source (the Census zip
    via /vsizip/, or any file with the same fields)."""
    source = DataSource(path)
    layer = source[0]
    for feature in layer:
        if kind == "county":
            code = feature.get("GEOID")
            state = feature.get("STUSPS") or ""
            name = f"{feature.get('NAMELSAD') or feature.get('NAME')}, {state}".strip(", ")
        else:
            code = feature.get("ZCTA5CE20") or feature.get("GEOID20")
            state = ""
            name = f"ZIP {code}"
        geom = GEOSGeometry(feature.geom.wkb, srid=4326)  # NAD83: close enough to WGS84
        if geom.geom_type == "Polygon":
            geom = MultiPolygon(geom, srid=4326)
        if geom.geom_type != "MultiPolygon" or not code:
            continue
        yield str(code)[:5], str(name)[:120], str(state)[:2], geom


MINIMUM = {"county": 3000, "zip": 30000}  # fewer: a truncated or wrong file


def _simplified(geom, tolerance):
    """A simplified, valid MultiPolygon (or None if nothing is left)."""
    out = geom.simplify(tolerance, preserve_topology=True)
    if not out.valid:
        out = out.make_valid()
    if out.geom_type == "Polygon":
        out = MultiPolygon(out, srid=4326)
    elif out.geom_type == "GeometryCollection":
        polys = [g for g in out if g.geom_type in ("Polygon", "MultiPolygon")]
        parts = [p for g in polys for p in (g if g.geom_type == "MultiPolygon" else [g])]
        out = MultiPolygon(*parts, srid=4326) if parts else None
    if out is None or out.geom_type != "MultiPolygon" or out.empty:
        return None
    out.srid = 4326
    return out


def load(kind, path, minimum=None):
    """Replace one kind of boundary from a file, a batch at a time (the ZIP file's shapes
    together would need far more memory than a small worker has). Simplified before they're
    stored, so each row is written once. All or nothing: a short or broken file changes
    nothing. Returns how many."""
    least = MINIMUM[kind] if minimum is None else minimum
    count = 0
    with transaction.atomic():
        Area.objects.filter(kind=kind).delete()
        batch = []
        for code, name, state, geom in features(path, kind):
            fine = _simplified(geom, SIMPLIFY[kind])
            if fine is None:
                continue
            batch.append(Area(kind=kind, code=code, name=name, state=state, geom=fine,
                              geom_coarse=_simplified(geom, COARSE[kind])))  # fmt: skip
            count += 1
            if len(batch) >= 500:
                Area.objects.bulk_create(batch)
                batch = []
        if batch:
            Area.objects.bulk_create(batch)
        if count < least:
            raise BoundaryError(f"Only {count} {kind} boundaries in the file; not replacing.")
        # Every licence's area of this kind is worked out again.
        column = "area_county" if kind == "county" else "area_zip"
        License.objects.exclude(**{column: None}).update(**{column: None})
    bump()
    return count


def download_and_load(kind):
    with _download(urls()[kind]) as tmp:
        return load(kind, f"/vsizip/{tmp.name}")


ASSIGN = """
UPDATE uls_license l SET {column} = a.code
FROM uls_area a
WHERE l.{column} IS NULL AND l.location IS NOT NULL AND a.kind = %(kind)s
  AND ST_Intersects(a.geom, l.location)
"""
UNMATCHED = """
UPDATE uls_license SET {column} = '' WHERE {column} IS NULL AND location IS NOT NULL
"""


def assign():
    """Give licences whose location changed their county and ZIP area. Returns how many
    were looked at. Nothing to do (or no boundaries yet): returns 0 quickly."""
    done = 0
    for kind, column in (("county", "area_county"), ("zip", "area_zip")):
        if not Area.objects.filter(kind=kind).exists():
            continue
        with connection.cursor() as cursor:
            cursor.execute(ASSIGN.format(column=column), {"kind": kind})
            done += cursor.rowcount
            cursor.execute(UNMATCHED.format(column=column))
            done += cursor.rowcount
    if done:
        bump()
    return done


def bump():
    """Counts changed: cached counts and shapes are stale."""
    try:
        cache.incr(VERSION_KEY)
    except ValueError:
        cache.set(VERSION_KEY, 2, None)


def version():
    return cache.get_or_set(VERSION_KEY, 1, None)


def counts(kind, shown, services):
    """{code: operators} for one kind of area (cached until the counts change)."""
    column = "area_county" if kind == "county" else "area_zip"
    key = f"uls:areacounts:{version()}:{kind}:{','.join(shown)}:{','.join(services)}"
    found = cache.get(key)
    if found is None:
        rows = (
            License.objects.filter(precision__in=shown, service__in=services)
            .exclude(**{column: ""})
            .exclude(**{f"{column}__isnull": True})
            .values_list(column)
            .annotate(n=Count("usi"))
        )
        found = dict(rows)
        cache.set(key, found, COUNT_SECONDS)
    return found


SHAPES = """
SELECT code, name, ST_AsGeoJSON({shape}, 4)
FROM uls_area
WHERE kind = %(kind)s AND geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)
"""


def _tolerance(kind, zoom):
    """Extra simplifying for a zoomed-out view (an administrator's "Show as" can ask for every
    ZIP code in the country): about half a screen pixel, past what the stored copy has."""
    if zoom is None:
        return 0
    pixel = 360 / (256 * 2 ** max(zoom, 0))
    return round(pixel / 2, 5) if pixel / 2 > COARSE[kind] else 0


def shapes(kind, box, coarse, shown, services, zoom=None):
    """[{code, name, n, geometry}] for the areas of one kind in the box that have operators,
    and the largest count (for shading)."""
    have = counts(kind, shown, services)
    west, south, east, north = box
    key = (
        f"uls:areashapes:{version()}:{kind}:{int(coarse)}:{round(west, 1)}:{round(south, 1)}:"
        f"{round(east, 1)}:{round(north, 1)}:{','.join(shown)}:{','.join(services)}"
    )
    tolerance = _tolerance(kind, zoom) if coarse else 0
    key += f":{tolerance}"
    found = cache.get(key)
    if found is not None:
        return found
    out = []
    with connection.cursor() as cursor:
        cursor.execute(
            SHAPES.format(
                shape=(
                    "ST_SimplifyPreserveTopology(geom_coarse, %(tol)s)"
                    if tolerance
                    else "geom_coarse"
                    if coarse
                    else "geom"
                ),
            ),
            {"kind": kind, "w": west, "s": south, "e": east, "n": north, "tol": tolerance},
        )
        for code, name, geometry in cursor.fetchall():
            n = have.get(code, 0)
            if n and geometry:
                out.append({"code": code, "name": name, "n": n, "geometry": json.loads(geometry)})
    found = (out, max(have.values(), default=0))
    cache.set(key, found, COUNT_SECONDS)
    return found
