"""NOAA Weather Radio coverage by county (FR-54), for the map.

Source: NWS's county coverage listing, www.weather.gov/source/nwr/JS/CCL.js, the data behind
weather.gov/nwr/county_coverage. It's JavaScript, one array per field (ST[0] = "AK";
COUNTY[0] = ...), one entry per county a transmitter broadcasts for: the transmitter
(callsign, frequency, site, power, status, programming office) and the county (name, SAME
code, and which part of it, if not all).

- SAME codes are PSSCCC: P is the part of the county (0 = all of it, 1-9 = Northwest, North,
  ... Southeast), SS the state FIPS code and CCC the county's. The county's UGC (ALC073) is
  its state's postal code + "C" + CCC; the map joins on that to the county zone shapes the
  app already keeps for the selected CWAs.
- REMARKS sometimes says more about the part ("W 1/2", "EXTREME SOUTH"); "ALL" or blank
  means the whole county.

The whole national list is kept (about 1,000 transmitters, 6,800 county rows) and replaced on
each fetch. It's fetched only while someone has the map layer on (as surface observations
and river gauges, see conditions.wanted), at most once per its poll interval (Config ->
Polling -> NOAA Weather Radio, daily by default), and then only downloaded when it has
changed (ETag).
"""

import logging
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.contrib.gis.geos import Point
from django.db import transaction
from django.utils import timezone

from apps.core import status

from .models import NwrCoverage, NwrTransmitter

logger = logging.getLogger(__name__)

FEED = "nwr"
PATH = "/source/nwr/JS/CCL.js"
PARTS = ["", "Northwest", "North", "Northeast", "West", "Central", "East", "Southwest", "South",
         "Southeast"]  # fmt: skip
STATUSES = {
    "NORMAL": NwrTransmitter.Status.NORMAL,
    "DEGRADED": NwrTransmitter.Status.DEGRADED,
    "OUT OF SERVICE": NwrTransmitter.Status.OUT_OF_SERVICE,
}
_ENTRY = re.compile(r'^\s*([A-Z]+)\[(\d+)\]\s*=\s*"(.*)";\s*$', re.M)
MAX_ROWS = 20000  # far more than there are; a runaway file stops here


def _part(same, remarks):
    """Which part of the county: "" for all of it."""
    where = PARTS[int(same[0])] if same[:1].isdigit() else ""
    note = " ".join(remarks.replace("|", ", ").split())
    if note.upper() == "ALL":
        note = ""
    if where and note:
        return f"{where} ({note})"[:100]
    return (where or note)[:100]


def parse(text):
    """CCL.js -> ({callsign: transmitter fields}, [coverage fields]). Entries missing a
    callsign, a usable SAME code or a frequency are skipped."""
    rows = defaultdict(dict)
    for name, index, value in _ENTRY.findall(text):
        i = int(index)
        if i < MAX_ROWS:
            rows[i][name] = value.strip()
    transmitters, coverage, seen = {}, [], set()
    for row in rows.values():
        callsign = row.get("CALLSIGN", "").upper()
        same = row.get("SAME", "")
        state = row.get("ST", "").upper()
        if not callsign or len(callsign) > 8 or not re.fullmatch(r"\d{6}", same):
            continue
        if not re.fullmatch(r"[A-Z]{2}", state):
            continue
        if callsign not in transmitters:
            try:
                freq = Decimal(row.get("FREQ", "")).quantize(Decimal("0.001"))
            except InvalidOperation:
                continue
            try:
                location = Point(float(row["LON"]), float(row["LAT"]), srid=4326)
            except (KeyError, ValueError):
                location = None
            power = row.get("PWR", "")
            wfo = [p.strip() for p in row.get("WFO", "").split("|") if p.strip()]
            transmitters[callsign] = {
                "site_name": row.get("SITENAME", "")[:100],
                "site_location": row.get("SITELOC", "")[:100],
                "state": row.get("SITESTATE", "")[:2].upper(),
                "frequency_mhz": freq,
                "location": location,
                "power_watts": int(power) if power.isdigit() else None,
                "status": STATUSES.get(row.get("STATUS", "").upper(), NwrTransmitter.Status.NORMAL),
                "office": ", ".join(wfo)[:60],
            }
        if (callsign, same) in seen:
            continue
        seen.add((callsign, same))
        coverage.append(
            {
                "callsign": callsign,
                "county": f"{state}C{same[3:]}",
                "same_code": same,
                "county_name": row.get("COUNTY", "")[:60],
                "part": _part(same, row.get("REMARKS", "")),
            }
        )
    return transmitters, coverage


def ingest(client, now=None):
    """Fetch and store the listing (when someone has the layer on); returns how many
    transmitters were stored, 0 when idle or on a failure."""
    from . import conditions

    now = now or timezone.now()
    if not conditions.is_wanted(FEED):
        status.set_feed(FEED, True, "Idle: no one has the layer on", now=now)
        return 0
    conditions._fetched(FEED, now)
    try:
        # Asked "has it changed?" (ETag): it changes when a transmitter's status does, a few
        # times a week, and it's about 1 MB. The ETag is kept once the new copy is stored.
        if not NwrTransmitter.objects.exists():
            client.forget_etag(PATH)  # nothing stored: fetch it whole
        text = client.get_text(PATH, use_etag=True, remember=False)
        if text is None:
            status.set_feed(FEED, True, "Unchanged since the last check (ETag)", now=now)
            return 0
        transmitters, coverage = parse(text or "")
        if len(transmitters) < 10 or not coverage:
            raise ValueError("The listing had no transmitters in it")
    except Exception as exc:  # noqa: BLE001  (the last good copy stays)
        client.forget_etag(PATH)
        logger.warning("NOAA Weather Radio listing failed: %s", exc)
        status.set_feed(FEED, False, str(exc)[:200], now=now)
        return 0
    with transaction.atomic():
        NwrCoverage.objects.all().delete()
        NwrTransmitter.objects.all().delete()
        NwrTransmitter.objects.bulk_create(
            NwrTransmitter(callsign=c, fetched_at=now, **fields)
            for c, fields in transmitters.items()
        )
        NwrCoverage.objects.bulk_create(
            (NwrCoverage(transmitter_id=row.pop("callsign"), **row) for row in coverage),
            batch_size=2000,
        )
    down = sum(t["status"] == NwrTransmitter.Status.OUT_OF_SERVICE for t in transmitters.values())
    degraded = sum(t["status"] == NwrTransmitter.Status.DEGRADED for t in transmitters.values())
    status.set_feed(
        FEED,
        True,
        f"{len(transmitters)} transmitters, {len(coverage)} county listings; "
        f"{down} out of service, {degraded} degraded",
        now=now,
    )
    client.commit_etag(PATH)
    return len(transmitters)


# What the map shows for a county: (label, colour), best first.
LEVELS = {
    "full": ("Covered", "#22c55e"),
    "partial": ("Partly covered", "#a3e635"),
    "degraded": ("Transmitter degraded", "#f59e0b"),
    "out": ("Transmitter out of service", "#ef4444"),
    "none": ("No transmitter listed", "#6b7280"),
}
STATUS_COLORS = {"normal": "#22c55e", "degraded": "#f59e0b", "out_of_service": "#ef4444"}


def level(listings):
    """A county's coverage from its [(transmitter status, part)] listings."""
    normal = [part for st, part in listings if st == NwrTransmitter.Status.NORMAL]
    if any(not part for part in normal):
        return "full"
    if normal:
        return "partial"
    if any(st == NwrTransmitter.Status.DEGRADED for st, _ in listings):
        return "degraded"
    return "out" if listings else "none"
