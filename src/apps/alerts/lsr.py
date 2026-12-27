"""Local Storm Report (LSR) parsing and ingest; HWO ingest.

LSR report blocks use fixed columns (NWS Directive 10-517):

    ..TIME...   ...EVENT...      ...CITY LOCATION...     ...LAT.LON...
    ..DATE...   ....MAG....      ..COUNTY LOCATION..ST.. ...SOURCE....
                ..REMARKS..

    0420 AM     Non-Tstm Wnd Gst 4 SE Frederick          34.34N 98.98W
    11/29/2026  M61 MPH          Tillman            OK   ASOS/AWOS

                Observation Site ID: KFDR

Times are local to the issuing office; the zone comes from the header's time line
("511 AM CST Sun Nov 29 2026").
"""

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.contrib.gis.geos import Point
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core import status

from .models import LocalStormReport, Office, TextProduct

logger = logging.getLogger(__name__)

TZ_OFFSETS = {
    "UTC": 0, "GMT": 0, "AST": -4, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5,
    "MST": -7, "MDT": -6, "PST": -8, "PDT": -7, "AKST": -9, "AKDT": -8,
    "HST": -10, "SST": -11, "CHST": 10,
}  # fmt: skip

_HEADER_TIME = re.compile(
    r"^\s*\d{3,4} [AP]M (?P<tz>[A-Z]{3,4}) [A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d{4}\s*$", re.M
)
_LINE1 = re.compile(r"^(?P<time>\d{4} [AP]M)\s{2,}")
_LATLON = re.compile(r"(?P<lat>\d+\.\d+)(?P<ns>[NS])\s+(?P<lon>\d+\.\d+)(?P<ew>[EW])")
_MAG = re.compile(r"^(?P<q>[EMU])?(?P<value>\d+(?:\.\d+)?)\s*(?P<units>[A-Z]+)?")


@dataclass
class ParsedReport:
    event_at: datetime
    event_type: str
    location: str
    county: str
    state: str
    source: str
    remarks: str
    magnitude: Decimal | None
    magnitude_units: str
    magnitude_qualifier: str
    lat: float
    lon: float

    def key(self, office):
        raw = f"{office}|{self.event_at.isoformat()}|{self.location.upper()}"
        return hashlib.sha256(raw.encode()).hexdigest()


def _tz(text):
    match = _HEADER_TIME.search(text)
    hours = TZ_OFFSETS.get(match["tz"], 0) if match else 0
    return dt_timezone(timedelta(hours=hours))


def parse_lsr(text):
    """Parse an LSR product's text into reports. Malformed blocks are skipped."""
    tz = _tz(text)
    lines = text.splitlines()
    reports = []
    i = 0
    while i < len(lines) - 1:
        line1 = lines[i]
        if not _LINE1.match(line1) or not re.match(r"^\d{2}/\d{2}/\d{4}", lines[i + 1]):
            i += 1
            continue
        line2 = lines[i + 1].ljust(80)
        line1 = line1.ljust(80)
        remarks, j = [], i + 2
        while j < len(lines) and not _LINE1.match(lines[j]) and not lines[j].startswith("&&"):
            if lines[j].strip():
                remarks.append(lines[j].strip())
            j += 1
        try:
            latlon = _LATLON.search(line1[53:])
            if not latlon:
                raise ValueError("no lat/lon")
            lat = float(latlon["lat"]) * (1 if latlon["ns"] == "N" else -1)
            lon = float(latlon["lon"]) * (-1 if latlon["ew"] == "W" else 1)
            local = datetime.strptime(f"{line2[:10]} {line1[:7]}", "%m/%d/%Y %I%M %p")
            mag = _MAG.match(line2[12:29].strip())
            magnitude = None
            if mag and mag["value"]:
                try:
                    magnitude = Decimal(mag["value"])
                except InvalidOperation:
                    magnitude = None
            reports.append(
                ParsedReport(
                    event_at=local.replace(tzinfo=tz).astimezone(UTC),
                    event_type=line1[12:29].strip(),
                    location=line1[29:53].strip(),
                    county=line2[29:48].strip(),
                    state=line2[48:53].strip()[:2],
                    source=line2[53:].strip(),
                    remarks=" ".join(remarks),
                    magnitude=magnitude,
                    magnitude_units=(mag["units"] or "") if mag else "",
                    magnitude_qualifier=(mag["q"] or "") if mag else "",
                    lat=lat,
                    lon=lon,
                )
            )
        except ValueError:
            logger.warning("Skipping malformed LSR block: %r", line1.strip())
        i = j
    return reports


def split_at_report(text, location, event_type=""):
    """Split an LSR product's text around one report's block, for showing the whole
    product with that report highlighted: (before, block, after). block is "" when the
    report can't be found (then before is the whole text)."""
    lines = text.splitlines()
    want_place, want_event = location.strip().upper(), event_type.strip().upper()
    for i, line in enumerate(lines):
        if not _LINE1.match(line):
            continue
        padded = line.ljust(80)
        if padded[29:53].strip().upper() != want_place:
            continue
        if want_event and padded[12:29].strip().upper() != want_event:
            continue
        j = i + 1
        while j < len(lines) and not _LINE1.match(lines[j]) and not lines[j].startswith("&&"):
            j += 1
        while j > i + 1 and not lines[j - 1].strip():
            j -= 1
        return (
            "\n".join(lines[:i]) + "\n",
            "\n".join(lines[i:j]),
            "\n" + "\n".join(lines[j:]),
        )
    return text, "", ""


@dataclass(frozen=True)
class ReportChange:
    report_id: int
    corrected: bool


_COMPARED = (
    "event_type", "magnitude", "magnitude_units", "magnitude_qualifier",
    "county", "state", "source", "remarks",
)  # fmt: skip


@transaction.atomic
def store_lsr_product(product, now):
    """Upsert the reports in one LSR product; corrections update in place."""
    changes = []
    for parsed in parse_lsr(product.product_text):
        key = parsed.key(product.office_id)
        values = {
            "event_type": parsed.event_type[:40],
            "magnitude": parsed.magnitude,
            "magnitude_units": parsed.magnitude_units[:10],
            "magnitude_qualifier": parsed.magnitude_qualifier[:1],
            "location": parsed.location[:100],
            "county": parsed.county[:60],
            "state": parsed.state,
            "source": parsed.source[:60],
            "remarks": parsed.remarks,
            "geom": Point(parsed.lon, parsed.lat, srid=4326),
        }
        existing = LocalStormReport.objects.select_for_update().filter(report_key=key).first()
        if existing is None:
            report = LocalStormReport.objects.create(
                text_product=product,
                first_text_product=product,
                office_id=product.office_id,
                event_at=parsed.event_at,
                report_key=key,
                received_at=now,
                **values,
            )
            changes.append(ReportChange(report.id, corrected=False))
            continue
        moved = existing.geom.distance(values["geom"]) > 1e-6
        if not moved and all(getattr(existing, f) == values[f] for f in _COMPARED):
            continue  # identical repeat, e.g. in a summary LSR
        for field, value in values.items():
            setattr(existing, field, value)
        existing.revision += 1
        existing.corrected_at = now
        existing.text_product = product
        existing.save()
        changes.append(ReportChange(existing.id, corrected=True))
    return changes


def _pushed(item, product_type, office):
    """True when NWWS-OI already gave this listed product (nwws_text): not fetched again."""
    from .nwws_text import twin

    return twin(product_type, office, parse_datetime(item["issuanceTime"])) is not None


def _store_product(data, product_type, office, now):
    return TextProduct.objects.create(
        product_id=data["id"],
        product_type=product_type,
        office=office,
        issued_at=parse_datetime(data["issuanceTime"]),
        product_text=data.get("productText") or "",
        received_at=now,
    )


def ingest_lsr(client, now=None, lookback_hours=24, max_products=20):
    """New LSR products for each selected office -> report changes."""
    now = now or timezone.now()
    changes = []
    for office in Office.objects.filter(is_selected=True):
        feed = f"lsr:{office.code}"
        try:
            listing = client.get_json(f"/products/types/LSR/locations/{office.code}", use_etag=True)
            if listing is None:
                status.set_feed(feed, True, "Unchanged (ETag)", now=now)
                continue
            cutoff = now - timedelta(hours=lookback_hours)
            items = [
                item
                for item in listing.get("@graph", [])
                if parse_datetime(item["issuanceTime"]) >= cutoff
            ][:max_products]
            known = set(
                TextProduct.objects.filter(product_id__in=[i["id"] for i in items]).values_list(
                    "product_id", flat=True
                )
            )
            new = 0
            # Oldest first, so corrections apply after the reports they correct.
            for item in sorted(items, key=lambda i: i["issuanceTime"]):
                if item["id"] in known or _pushed(item, "LSR", office):
                    continue
                data = client.get_json(f"/products/{item['id']}")
                product = _store_product(data, "LSR", office, now)
                changes.extend(store_lsr_product(product, now))
                new += 1
            status.set_feed(feed, True, f"{new} new product(s)", now=now)
        except Exception as exc:
            logger.exception("LSR ingest failed for %s", office.code)
            status.set_feed(feed, False, str(exc)[:200], now=now)
    return changes


TEXT_PRODUCT_TYPES = {
    "HWO": "Hazardous Weather Outlook",
    "FTM": "Free Text Message (radar status)",
    "PNS": "Public Information Statement",
}
# HWO: only the newest matters. FTM/PNS: every new product counts (several a day).
_NEWEST_ONLY = {"HWO"}


def ingest_text_products(client, product_types, now=None, lookback_hours=24, max_products=10):
    """New text products (HWO / FTM / PNS) per selected office -> new TextProduct ids.

    Uses the product listing, not .../latest: the API answers /latest with HTTP 500 when an
    office has issued none recently (observed 2026-11-29), while the listing is just empty.
    """
    now = now or timezone.now()
    new_ids = []
    for product_type in sorted(set(product_types) & set(TEXT_PRODUCT_TYPES)):
        for office in Office.objects.filter(is_selected=True):
            feed = f"{product_type.lower()}:{office.code}"
            try:
                listing = client.get_json(
                    f"/products/types/{product_type}/locations/{office.code}", use_etag=True
                )
                if listing is None:
                    status.set_feed(feed, True, "Unchanged (ETag)", now=now)
                    continue
                items = listing.get("@graph", [])
                if not items:
                    status.set_feed(feed, True, f"No {product_type} issued recently", now=now)
                    continue
                if product_type in _NEWEST_ONLY:
                    wanted = [max(items, key=lambda i: i["issuanceTime"])]
                else:
                    cutoff = now - timedelta(hours=lookback_hours)
                    recent = [i for i in items if parse_datetime(i["issuanceTime"]) >= cutoff]
                    wanted = sorted(recent, key=lambda i: i["issuanceTime"])[-max_products:]
                known = set(
                    TextProduct.objects.filter(
                        product_id__in=[i["id"] for i in wanted]
                    ).values_list("product_id", flat=True)
                )
                for item in wanted:
                    if item["id"] in known or _pushed(item, product_type, office):
                        continue
                    data = client.get_json(f"/products/{item['id']}")
                    new_ids.append(_store_product(data, product_type, office, now).id)
                newest = max(items, key=lambda i: i["issuanceTime"])["issuanceTime"]
                status.set_feed(feed, True, f"Latest {newest[:16]}Z", now=now)
            except Exception as exc:
                logger.exception("%s ingest failed for %s", product_type, office.code)
                status.set_feed(feed, False, str(exc)[:200], now=now)
    return new_ids


def ingest_hwo(client, now=None):
    """Newest Hazardous Weather Outlook per selected office (see ingest_text_products)."""
    return ingest_text_products(client, ["HWO"], now=now)
