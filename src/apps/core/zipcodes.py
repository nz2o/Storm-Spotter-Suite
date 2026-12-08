"""US ZIP code centres (FR-86), from the Census Bureau's ZCTA Gazetteer file: one internal
point per ZIP Code Tabulation Area. Public domain, about 33,000 rows, a 1 MB download.

load() replaces the table whole. resolve() finds a ZIP's centre in the table, else asks the
site's geocoders (Config → Reports), for ZIPs the Census file doesn't list (PO-box-only and
new ZIPs).
"""

import io
import logging
import zipfile

import httpx
from django.conf import settings
from django.contrib.gis.geos import Point
from django.db import transaction

from .models import SiteSetting, ZipCentroid

logger = logging.getLogger(__name__)

STATUS_KEY = "zip_centroids.loaded"
MAX_BYTES = 20 * 1024 * 1024


class ZipLoadError(Exception):
    pass


def _rows(data):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        name = next(n for n in archive.namelist() if n.lower().endswith(".txt"))
        text = archive.read(name).decode("utf-8", "replace")
    except (zipfile.BadZipFile, StopIteration, KeyError) as exc:
        raise ZipLoadError("That isn't the Census ZCTA Gazetteer zip file.") from exc
    lines = text.splitlines()
    header = [h.strip().upper() for h in lines[0].split("\t")] if lines else []
    try:
        i_zip, i_lat, i_lon = (
            header.index("GEOID"),
            header.index("INTPTLAT"),
            header.index("INTPTLONG"),
        )
    except ValueError as exc:
        raise ZipLoadError("The file doesn't have GEOID / INTPTLAT / INTPTLONG columns.") from exc
    for line in lines[1:]:
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) <= max(i_zip, i_lat, i_lon):
            continue
        code = cols[i_zip]
        try:
            lat, lon = float(cols[i_lat]), float(cols[i_lon])
        except ValueError:
            continue
        if len(code) == 5 and code.isdigit() and -90 <= lat <= 90 and -180 <= lon <= 180:
            yield code, lat, lon


def load(url=None, data=None, now=None):
    """Download (or take) the Census file and replace the table. Returns the row count."""
    from django.utils import timezone

    url = url or settings.ZIP_CENTROIDS_URL
    if data is None:
        try:
            with httpx.Client(timeout=60, follow_redirects=True) as client:
                response = client.get(url, headers={"User-Agent": "storm-spotter-suite"})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ZipLoadError(f"Couldn't download it ({type(exc).__name__}).") from exc
        if len(response.content) > MAX_BYTES:
            raise ZipLoadError("The download is larger than expected.")
        data = response.content
    rows = [
        ZipCentroid(zip_code=z, location=Point(lon, lat, srid=4326)) for z, lat, lon in _rows(data)
    ]
    if len(rows) < 1000:
        raise ZipLoadError(f"Only {len(rows)} ZIP codes in the file; not replacing the table.")
    with transaction.atomic():
        ZipCentroid.objects.all().delete()
        ZipCentroid.objects.bulk_create(rows, batch_size=5000)
        SiteSetting.objects.update_or_create(
            key=STATUS_KEY,
            defaults={"value": {"at": (now or timezone.now()).isoformat(), "rows": len(rows),
                                "url": url}},
        )  # fmt: skip
        SiteSetting.objects.filter(key=STATUS_KEY + ".error").delete()
    return len(rows)


def status():
    row = SiteSetting.objects.filter(key=STATUS_KEY).first()
    value = row.value if row and isinstance(row.value, dict) else {}
    error = SiteSetting.objects.filter(key=STATUS_KEY + ".error").first()
    from django.utils.dateparse import parse_datetime

    at = parse_datetime(value.get("at") or "") if value.get("at") else None
    return {"count": ZipCentroid.objects.count(), "error": error.value if error else "",
            "rows": value.get("rows"), "at": at}  # fmt: skip


def resolve(code):
    """A Point for a 5-digit ZIP, or None: the Census centre, else the site's geocoders."""
    code = (code or "").strip()
    if len(code) != 5 or not code.isdigit():
        return None
    row = ZipCentroid.objects.filter(zip_code=code).first()
    if row is not None:
        return row.location
    try:
        from apps.accounts import places

        found = places.lookup(f"{code}, USA")
    except Exception:  # noqa: BLE001  a geocoder hiccup just leaves it unplaced
        logger.info("ZIP %s: geocoder lookup failed", code, exc_info=True)
        return None
    if not found:
        return None
    lat, lon = found
    return Point(lon, lat, srid=4326)
