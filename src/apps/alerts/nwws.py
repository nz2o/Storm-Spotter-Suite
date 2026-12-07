"""NWWS-OI: short-duration warnings straight from the NWS text product (owner request
2026-12-06).

api.weather.gov publishes a warning about a minute (sometimes three) after the office
issues it. NWWS-OI (NOAA Weather Wire Service Open Interface) pushes the text product within
seconds. The listener (nwws_listener.py, its own `nwws` service) hands each product from the
selected CWAs to ingest_product(), which turns every segment into the same shape as an
api.weather.gov feature and stores it through the normal ingest path, so alert identity,
status and Slack relay work exactly as they do for the API.

The API keeps polling either way and is the fallback:
  * NWWS first (the usual case): the API's copy of the same message is stored too and only
    refreshes the Slack post in place with the API's fuller text (no second post, no reply).
  * API first (NWWS down, expired login, or slower that time): the NWWS copy is ignored.
The two copies of one message are "twins": same alert, same P-VTEC string, sent within a few
minutes of each other (the WMO header and the CAP sent time can differ by a minute).

Only short-duration, polygon-based warnings and the statements that update them are taken
from NWWS (PILS below): that's where seconds matter. Everything else stays API-only.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from django.utils import timezone

from . import vtec as vtec_mod

logger = logging.getLogger(__name__)

# AWIPS product categories taken from NWWS (first three letters of the AWIPS id).
PILS = {
    "TOR": "Tornado Warning",
    "SVR": "Severe Thunderstorm Warning",
    "SVS": "Severe Weather Statement",
    "FFW": "Flash Flood Warning",
    "FFS": "Flash Flood Statement",
    "EWW": "Extreme Wind Warning",
    "SQW": "Snow Squall Warning",
    "DSW": "Dust Storm Warning",
    "SMW": "Special Marine Warning",
    "MWS": "Marine Weather Statement",
}
# VTEC phenomenon/significance -> api.weather.gov event name. Segments for anything else
# (e.g. a flood advisory inside an FFS) are left to the API.
EVENTS = {
    ("TO", "W"): "Tornado Warning",
    ("SV", "W"): "Severe Thunderstorm Warning",
    ("FF", "W"): "Flash Flood Warning",
    ("EW", "W"): "Extreme Wind Warning",
    ("SQ", "W"): "Snow Squall Warning",
    ("DS", "W"): "Dust Storm Warning",
    ("MA", "W"): "Special Marine Warning",
}
TWIN_WINDOW = timedelta(minutes=5)

_VTEC_RE = re.compile(
    r"/[OTEX]\.[A-Z]{3}\.[A-Z]{4}\.[A-Z]{2}\.[A-Z]\.\d{4}\.\d{6}T\d{4}Z-\d{6}T\d{4}Z/"
)
_UGC_START = re.compile(r"^[A-Z]{2}[CZ]\d{3}")
_UGC_END = re.compile(r"\d{6}-\s*$")
_ISSUED = re.compile(r"^\d{3,4} (AM|PM) [A-Z]{3,4} [A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2} \d{4}$")
_WMO = re.compile(r"^([A-Z]{4}\d{2}) ([A-Z]{4}) (\d{6})")
# "TAG...VALUE" lines near the end of a warning -> CAP parameter names.
_TAGS = {
    "TORNADO": "tornadoDetection",
    "TORNADO DAMAGE THREAT": "tornadoDamageThreat",
    "MAX HAIL SIZE": "maxHailSize",
    "MAX WIND GUST": "maxWindGust",
    "HAIL THREAT": "hailThreat",
    "WIND THREAT": "windThreat",
    "THUNDERSTORM DAMAGE THREAT": "thunderstormDamageThreat",
    "FLASH FLOOD": "flashFloodDetection",
    "FLASH FLOOD DAMAGE THREAT": "flashFloodDamageThreat",
    "SNOW SQUALL": "snowSquallDetection",
    "SNOW SQUALL IMPACT": "snowSquallImpact",
    "WATERSPOUT": "waterspoutDetection",
}
_TAG_RE = re.compile(r"^([A-Z][A-Z ]+?)\.\.\.(.+)$")
_PRECAUTIONS = "PRECAUTIONARY/PREPAREDNESS ACTIONS..."


def normalize(text):
    """NWWS-OI text arrives with CR/LF variants and often every line doubled-spaced."""
    text = (text or "").replace("\r\r\n", "\n").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    nonblank = [i for i, line in enumerate(lines) if line.strip()]
    if len(nonblank) > 4:
        # Double-spaced if (almost) every text line is followed by a blank one.
        doubled = sum(1 for i in nonblank if i + 1 < len(lines) and not lines[i + 1].strip())
        if doubled >= 0.9 * len(nonblank):
            text = re.sub(r"\n\n", "\n", text)
    return text.strip("\n")


def parse_ugc(block):
    """'ALC007-073>075-MSC001-061545-' -> (['ALC007', 'ALC073', ... 'MSC001'], 'DDHHMM')."""
    codes, prefix, expiry = [], "", None
    for token in block.replace("\n", "").replace(" ", "").split("-"):
        if not token:
            continue
        if re.fullmatch(r"\d{6}", token):
            expiry = token
            continue
        match = re.fullmatch(r"([A-Z]{2}[CZ])?(\d{3})(?:>(\d{3}))?", token)
        if not match:
            continue
        prefix = match[1] or prefix
        if not prefix:
            continue
        first = int(match[2])
        last = int(match[3]) if match[3] else first
        codes.extend(f"{prefix}{n:03d}" for n in range(first, last + 1))
    return codes, expiry


def parse_polygon(lines):
    """LAT...LON block -> GeoJSON Polygon (lon west is negative), or None."""
    numbers, inside = [], False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("LAT...LON"):
            inside = True
            stripped = stripped[len("LAT...LON") :]
        elif not inside:
            continue
        elif not re.fullmatch(r"[\d ]+", stripped):
            break
        numbers.extend(int(n) for n in stripped.split())
    if len(numbers) < 6 or len(numbers) % 2:
        return None
    ring = [
        [-(lon / 100.0), lat / 100.0] for lat, lon in zip(numbers[::2], numbers[1::2], strict=True)
    ]
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return {"type": "Polygon", "coordinates": [ring]}


def _from_ddhhmm(ddhhmm, around):
    """WMO/UGC day-hour-minute (UTC) -> datetime nearest `around`."""
    day, hour, minute = int(ddhhmm[:2]), int(ddhhmm[2:4]), int(ddhhmm[4:6])
    base = around.astimezone(UTC)
    best = None
    for month_shift in (-1, 0, 1):
        year, month = base.year, base.month + month_shift
        if month == 0:
            year, month = year - 1, 12
        elif month == 13:
            year, month = year + 1, 1
        try:
            candidate = datetime(year, month, day, hour, minute, tzinfo=UTC)
        except ValueError:
            continue
        if best is None or abs(candidate - base) < abs(best - base):
            best = candidate
    return best


@dataclass
class Segment:
    vtec: list
    zones: list
    expiry: datetime | None
    polygon: dict | None
    headline: str
    description: str
    instruction: str
    issued_text: str
    params: dict = field(default_factory=dict)
    text: str = ""


@dataclass
class Product:
    awips_id: str
    wmo: str
    issued: datetime
    office_name: str
    segments: list


def parse_product(text, awips_id="", issued=None, now=None):
    """Text product -> Product with one Segment per $$-separated UGC segment that has an
    operational P-VTEC. Lenient: anything it can't read is left out, never raised."""
    now = now or timezone.now()
    text = normalize(text)
    lines = text.split("\n")
    wmo, wmo_time = "", None
    for line in lines[:5]:
        match = _WMO.match(line.strip())
        if match:
            wmo = f"{match[1]} {match[2]} {match[3]}"
            wmo_time = _from_ddhhmm(match[3], now)
            break
    if not awips_id:
        for line in lines[:6]:
            if re.fullmatch(r"[A-Z0-9]{4,6}", line.strip()) and not _WMO.match(line.strip()):
                awips_id = line.strip()
                break
    office_name = ""
    for line in lines[:40]:
        if line.strip().startswith("National Weather Service "):
            office_name = line.strip()[len("National Weather Service ") :]
            break

    segments = []
    for chunk in re.split(r"(?m)^\s*\$\$\s*$", text):
        segment = _parse_segment(chunk.split("\n"), wmo_time or issued or now)
        if segment is not None:
            segments.append(segment)
    return Product(
        awips_id=awips_id,
        wmo=wmo,
        issued=issued or wmo_time or now,
        office_name=office_name,
        segments=segments,
    )


def _parse_segment(lines, around):
    vtecs = [m.group(0) for line in lines for m in _VTEC_RE.finditer(line)]
    if not vtec_mod.parse_all(vtecs):
        return None
    start = next((i for i, line in enumerate(lines) if _UGC_START.match(line.strip())), None)
    zones, expiry = [], None
    if start is not None:
        block = []
        for line in lines[start:]:
            block.append(line.strip())
            if _UGC_END.search(line):
                break
        zones, ddhhmm = parse_ugc("".join(block))
        expiry = _from_ddhhmm(ddhhmm, around) if ddhhmm else None

    # Body: after the (last) issuance-time line, up to && / LAT...LON.
    issued_at = max(
        (i for i, line in enumerate(lines) if _ISSUED.match(line.strip())), default=None
    )
    issued_text = lines[issued_at].strip() if issued_at is not None else ""
    body_start = issued_at + 1 if issued_at is not None else 0
    if issued_at is None:
        vtec_lines = [i for i, line in enumerate(lines) if _VTEC_RE.search(line)]
        body_start = (vtec_lines[-1] + 1) if vtec_lines else 0
    body, tail = [], []
    for i, line in enumerate(lines[body_start:], start=body_start):
        stripped = line.strip()
        if stripped == "&&" or stripped.startswith("LAT...LON"):
            tail = lines[i:]
            break
        body.append(line.rstrip())
    else:
        tail = []

    # Headline: leading "...TEXT..." lines (statements; new warnings have none).
    while body and not body[0].strip():
        body.pop(0)
    headline_lines = []
    if body and body[0].strip().startswith("..."):
        while body:
            line = body.pop(0).strip()
            headline_lines.append(line)
            if line.endswith("...") and len(" ".join(headline_lines)) > 3:
                break
    headline = " ".join(headline_lines).strip(".").strip()

    text_body = "\n".join(body).strip()
    description, _, instruction = text_body.partition(_PRECAUTIONS)
    params = {}
    for line in tail:
        match = _TAG_RE.match(line.strip())
        if match and match[1].strip() in _TAGS:
            params[_TAGS[match[1].strip()]] = [match[2].strip()]
    return Segment(
        vtec=vtecs,
        zones=zones,
        expiry=expiry,
        polygon=parse_polygon(tail),
        headline=headline,
        description=_paragraphs(description),
        instruction=_paragraphs(instruction),
        issued_text=issued_text,
        params=params,
        text="\n".join(lines).strip(),
    )


def _paragraphs(text):
    """Re-flow hard-wrapped product text into paragraphs, as the API's CAP text reads."""
    paragraphs = re.split(r"\n\s*\n", text.strip())
    out = []
    for para in paragraphs:
        lines = [line.strip() for line in para.split("\n") if line.strip()]
        if lines:
            out.append("\n".join(lines))
    return "\n\n".join(out)


def _area_desc(zones):
    from .models import Zone

    names = dict(Zone.objects.filter(ugc__in=zones).values_list("ugc", "name").exclude(name=""))
    parts = []
    for ugc in zones:
        name = names.get(ugc)
        part = f"{name}, {ugc[:2]}" if name else ugc
        if part not in parts:
            parts.append(part)
    return "; ".join(parts)


def _iso(value):
    return value.astimezone(UTC).isoformat() if value else None


def to_features(product, stanza_id, now=None):
    """Product -> api.weather.gov-shaped features, one per event, for ingest.process_feature.

    A statement can carry two segments for one event: the part cancelled and the part that
    continues. The continuing one is the event's current state (and its polygon is what's
    left), so a terminal segment is used only when the whole event ends."""
    now = now or timezone.now()
    by_event = {}
    for index, segment in enumerate(product.segments):
        primary = vtec_mod.primary(vtec_mod.parse_all(segment.vtec))
        if primary is None or (primary.phenomenon, primary.significance) not in EVENTS:
            continue
        key = (primary.office, primary.phenomenon, primary.significance, primary.etn)
        current = by_event.get(key)
        if current is None or (current[2].is_terminal and not primary.is_terminal):
            by_event[key] = (index, segment, primary)

    features = []
    for index, segment, primary in by_event.values():
        event = EVENTS[(primary.phenomenon, primary.significance)]
        ends = primary.ends or segment.expiry
        headline = segment.headline
        if not headline:
            until = f" until {_local_until(segment)}" if _local_until(segment) else ""
            office = f" by NWS {product.office_name}" if product.office_name else ""
            headline = (
                f"{event} issued {segment.issued_text or _iso(product.issued)}{until}{office}"
            )
        params = dict(segment.params)
        params.update(
            {
                "VTEC": segment.vtec,
                "NWSheadline": [headline],
                "AWIPSidentifier": [product.awips_id],
                "WMOidentifier": [product.wmo] if product.wmo else [],
            }
        )
        tornado = primary.phenomenon == "TO" or primary.phenomenon == "EW"
        observed = any("OBSERVED" in (v[0] or "") for k, v in params.items() if "Detection" in k)
        features.append(
            {
                "id": f"nwws:{stanza_id}:{index}",
                "type": "Feature",
                "geometry": segment.polygon,
                "properties": {
                    "id": f"nwws:{stanza_id}:{index}"[:200],
                    "event": event,
                    "status": "Actual",
                    "messageType": "Alert" if primary.action == "NEW" else "Update",
                    "sent": _iso(product.issued),
                    "effective": _iso(product.issued),
                    "onset": _iso(primary.begins or product.issued),
                    "expires": _iso(segment.expiry or ends),
                    "ends": _iso(ends),
                    "severity": "Extreme" if tornado else "Severe",
                    "certainty": "Observed" if observed else "Likely",
                    "urgency": "Immediate",
                    "headline": headline,
                    "description": segment.description,
                    "instruction": segment.instruction,
                    "areaDesc": _area_desc(segment.zones),
                    "geocode": {"UGC": segment.zones},
                    "parameters": params,
                    "references": [],
                    "senderName": f"NWS {product.office_name}".strip(),
                    "nwwsText": segment.text[:20000],
                },
            }
        )
    return features


def _local_until(segment):
    """'945 AM CST' from '* Until 945 AM CST.' in a new warning's bullets."""
    match = re.search(r"\*\s*Until ([^.\n]+)", segment.description)
    return match[1].strip() if match else ""


def ingest_product(text, meta, client, now=None):
    """One NWWS product -> list of AlertChange (to hand to the relay).

    meta: the NWWS-OI stanza attributes (awipsid, issue, id, cccc, ttaaii)."""
    from .ingest import process_feature
    from .models import Office

    now = now or timezone.now()
    awips_id = (meta.get("awipsid") or "").upper()
    issued = _parse_issue(meta.get("issue"))
    product = parse_product(text, awips_id=awips_id, issued=issued, now=now)
    if product.awips_id[:3] not in PILS:
        return []
    selected = set(Office.objects.filter(is_selected=True).values_list("code", flat=True))
    stanza_id = meta.get("id") or f"{product.wmo.replace(' ', '')}-{product.awips_id}"
    changes = []
    for feature in to_features(product, stanza_id, now):
        try:
            changes.extend(process_feature(feature, selected, client, now, source="nwws"))
        except Exception:
            logger.exception("Failed to ingest NWWS product %s", product.awips_id)
    return changes


def _parse_issue(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
