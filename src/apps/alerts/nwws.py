"""NWWS-OI: watches, warnings and advisories straight from the NWS text product (owner
requests 2026-12-06, warnings; 2026-12-27, everything else NWWS-OI carries with VTEC).

api.weather.gov publishes a warning about a minute (sometimes three) after the office
issues it. NWWS-OI (NOAA Weather Wire Service Open Interface) pushes the text product within
seconds. The listener (nwws_listener.py, its own `nwws` service) hands each product from the
selected CWAs to ingest_product(), which turns every event in it into the same shape as an
api.weather.gov feature and stores it through the normal ingest path, so alert identity,
status and Slack relay work exactly as they do for the API.

The API keeps polling either way and is the fallback:
  * NWWS first (the usual case): the API's copy of the same message is stored too and only
    refreshes the Slack post in place with the API's fuller text (no second post, no reply).
  * API first (NWWS down, expired login, or slower that time): the NWWS copy is ignored.
The two copies of one message are "twins": same alert, same P-VTEC string, sent within a few
minutes of each other (the WMO header and the CAP sent time can differ by a minute).

Taken from NWWS: every product type in PILS, i.e. the ones that carry P-VTEC (short-fused
warnings and their statements; watches via the office's WCN; winter, non-precipitation,
flood, fire, marine, coastal and tropical products). Segments whose VTEC isn't in EVENTS,
and products without VTEC (Special Weather Statements, Air Quality Alerts), stay API-only.
A product that splits one event over several segments (one per group of zones) becomes
one feature with all of them, as the API's separate CAP messages are combined at ingest.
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
    "WCN": "Watch County Notification",
    "WSW": "Winter Weather Message",
    "NPW": "Non-Precipitation Weather Message",
    "FFA": "Flood Watch",
    "FLW": "Flood Warning",
    "FLS": "Flood Statement",
    "RFW": "Fire Weather Watch / Red Flag Warning",
    "CFW": "Coastal Hazard Message",
    "MWW": "Marine Weather Message",
    "CWF": "Coastal Waters Forecast",
    "NSH": "Nearshore Marine Forecast",
    "TCV": "Tropical Cyclone Watch/Warning",
}
# Short-fused, polygon-based warnings: Immediate urgency (the API's own values arrive later).
SHORT_FUSED = {
    ("TO", "W"),
    ("SV", "W"),
    ("FF", "W"),
    ("EW", "W"),
    ("SQ", "W"),
    ("DS", "W"),
    ("MA", "W"),
}
# VTEC phenomenon/significance -> api.weather.gov event name (names as on the NWS hazard
# list, data/nws_hazard_colors.json). Segments for anything else are left to the API.
EVENTS = {
    ("TO", "W"): "Tornado Warning",
    ("SV", "W"): "Severe Thunderstorm Warning",
    ("FF", "W"): "Flash Flood Warning",
    ("EW", "W"): "Extreme Wind Warning",
    ("SQ", "W"): "Snow Squall Warning",
    ("DS", "W"): "Dust Storm Warning",
    ("MA", "W"): "Special Marine Warning",
    ("TO", "A"): "Tornado Watch",
    ("SV", "A"): "Severe Thunderstorm Watch",
    ("FF", "A"): "Flash Flood Watch",
    ("FA", "A"): "Flood Watch",
    ("FL", "A"): "Flood Watch",
    ("FA", "W"): "Flood Warning",
    ("FL", "W"): "Flood Warning",
    ("FA", "Y"): "Flood Advisory",
    ("FL", "Y"): "Flood Advisory",
    ("LO", "Y"): "Low Water Advisory",
    ("WS", "A"): "Winter Storm Watch",
    ("WS", "W"): "Winter Storm Warning",
    ("WW", "Y"): "Winter Weather Advisory",
    ("BZ", "W"): "Blizzard Warning",
    ("IS", "W"): "Ice Storm Warning",
    ("LE", "W"): "Lake Effect Snow Warning",
    ("EC", "A"): "Extreme Cold Watch",
    ("EC", "W"): "Extreme Cold Warning",
    ("CW", "Y"): "Cold Weather Advisory",
    ("EH", "A"): "Extreme Heat Watch",
    ("EH", "W"): "Extreme Heat Warning",
    ("HT", "Y"): "Heat Advisory",
    ("FZ", "A"): "Freeze Watch",
    ("FZ", "W"): "Freeze Warning",
    ("FR", "Y"): "Frost Advisory",
    ("HW", "A"): "High Wind Watch",
    ("HW", "W"): "High Wind Warning",
    ("WI", "Y"): "Wind Advisory",
    ("LW", "Y"): "Lake Wind Advisory",
    ("BW", "Y"): "Brisk Wind Advisory",
    ("FG", "Y"): "Dense Fog Advisory",
    ("MF", "Y"): "Dense Fog Advisory",
    ("ZF", "Y"): "Freezing Fog Advisory",
    ("SM", "Y"): "Dense Smoke Advisory",
    ("MS", "Y"): "Dense Smoke Advisory",
    ("AS", "Y"): "Air Stagnation Advisory",
    ("AF", "W"): "Ashfall Warning",
    ("AF", "Y"): "Ashfall Advisory",
    ("MH", "W"): "Ashfall Warning",
    ("MH", "Y"): "Ashfall Advisory",
    ("DU", "W"): "Blowing Dust Warning",
    ("DU", "Y"): "Blowing Dust Advisory",
    ("DS", "Y"): "Dust Advisory",
    ("FW", "A"): "Fire Weather Watch",
    ("FW", "W"): "Red Flag Warning",
    ("CF", "A"): "Coastal Flood Watch",
    ("CF", "W"): "Coastal Flood Warning",
    ("CF", "Y"): "Coastal Flood Advisory",
    ("CF", "S"): "Coastal Flood Statement",
    ("LS", "A"): "Lakeshore Flood Watch",
    ("LS", "W"): "Lakeshore Flood Warning",
    ("LS", "Y"): "Lakeshore Flood Advisory",
    ("LS", "S"): "Lakeshore Flood Statement",
    ("SU", "W"): "High Surf Warning",
    ("SU", "Y"): "High Surf Advisory",
    ("BH", "S"): "Beach Hazards Statement",
    ("RP", "S"): "Rip Current Statement",
    ("SC", "Y"): "Small Craft Advisory",
    ("SI", "Y"): "Small Craft Advisory",
    ("SW", "Y"): "Small Craft Advisory",
    ("RB", "Y"): "Small Craft Advisory",
    ("GL", "A"): "Gale Watch",
    ("GL", "W"): "Gale Warning",
    ("SR", "A"): "Storm Watch",
    ("SR", "W"): "Storm Warning",
    ("HF", "A"): "Hurricane Force Wind Watch",
    ("HF", "W"): "Hurricane Force Wind Warning",
    ("SE", "A"): "Hazardous Seas Watch",
    ("SE", "W"): "Hazardous Seas Warning",
    ("UP", "A"): "Heavy Freezing Spray Watch",
    ("UP", "W"): "Heavy Freezing Spray Warning",
    ("UP", "Y"): "Freezing Spray Advisory",
    ("TR", "A"): "Tropical Storm Watch",
    ("TR", "W"): "Tropical Storm Warning",
    ("HU", "A"): "Hurricane Watch",
    ("HU", "W"): "Hurricane Warning",
    ("TY", "A"): "Typhoon Watch",
    ("TY", "W"): "Typhoon Warning",
    ("SS", "A"): "Storm Surge Watch",
    ("SS", "W"): "Storm Surge Warning",
}
TWIN_WINDOW = timedelta(minutes=5)

_VTEC_RE = re.compile(
    r"/[OTEX]\.[A-Z]{3}\.[A-Z]{4}\.[A-Z]{2}\.[A-Z]\.\d{4}\.\d{6}T\d{4}Z-\d{6}T\d{4}Z/"
)
_UGC_START = re.compile(r"^[A-Z]{2}[CZ]\d{3}")
_UGC_END = re.compile(r"\d{6}-\s*$")
# "916 AM CST Sun Dec 6 2026" (older products, such as WCNs, are all capitals)
_ISSUED = re.compile(
    r"^\d{3,4} (AM|PM) [A-Z]{3,4} [A-Z][A-Za-z]{2} [A-Z][A-Za-z]{2} \d{1,2} \d{4}$"
)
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
    headlines: list = field(default_factory=list)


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
        if line.strip().upper().startswith("NATIONAL WEATHER SERVICE "):
            office_name = line.strip()[len("National Weather Service ") :]
            if office_name.isupper():
                office_name = " ".join(  # "PEACHTREE CITY GA" -> "Peachtree City GA"
                    w if len(w) == 2 else w.capitalize() for w in office_name.split()
                )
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

    # Body: after the (last) issuance-time line and the VTEC lines (a WCN gives its time
    # only in the product header, above them), up to && / LAT...LON.
    issued_at = max(
        (i for i, line in enumerate(lines) if _ISSUED.match(line.strip())), default=None
    )
    issued_text = lines[issued_at].strip() if issued_at is not None else ""
    vtec_lines = [i for i, line in enumerate(lines) if _VTEC_RE.search(line)]
    body_start = max(
        issued_at + 1 if issued_at is not None else 0,
        vtec_lines[-1] + 1 if vtec_lines else 0,
    )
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
    # A segment with two hazards has a headline for each ("...WIND ADVISORY REMAINS...").
    headlines = []
    while body and body[0].strip().startswith("..."):
        headline_lines = []
        while body:
            line = body.pop(0).strip()
            headline_lines.append(line)
            if line.endswith("...") and len(" ".join(headline_lines)) > 3:
                break
        headlines.append(" ".join(headline_lines).strip(".").strip())
        while body and not body[0].strip():
            body.pop(0)
    headline = headlines[0] if headlines else ""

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
        headlines=headlines,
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


def _cap_levels(primary):
    """(severity, certainty, urgency) as the API usually gives them for this kind of event;
    the API's own values replace these when its copy arrives."""
    kind = (primary.phenomenon, primary.significance)
    if kind in SHORT_FUSED:
        severe = "Extreme" if primary.phenomenon in ("TO", "EW") else "Severe"
        return severe, "Likely", "Immediate"
    return {
        "W": ("Severe", "Likely", "Expected"),
        "A": ("Severe", "Possible", "Future"),
        "Y": ("Moderate", "Likely", "Expected"),
    }.get(primary.significance, ("Minor", "Possible", "Expected"))


def _merge_polygons(polygons):
    polygons = [p for p in polygons if p]
    if len(polygons) < 2:
        return polygons[0] if polygons else None
    return {"type": "MultiPolygon", "coordinates": [p["coordinates"] for p in polygons]}


def _joined(values):
    return "\n\n".join(dict.fromkeys(v for v in values if v))


def to_features(product, stanza_id, now=None):
    """Product -> api.weather.gov-shaped features, one per event, for ingest.process_feature.

    An event can span several segments: zone products (WSW, NPW, ...) give each group of
    zones its own segment, and a statement can cancel part of a warning and continue the
    rest. The event's current state is the segments that continue it, combined (zones,
    polygons, text); the terminal segments are used only when the whole event ends."""
    now = now or timezone.now()
    by_event = {}
    for index, segment in enumerate(product.segments):
        # Ingest keys a message to its first VTEC (vtec.primary), so each event's feature
        # leads with that event's string. A segment can carry several events (a Freezing
        # Fog Advisory and a Wind Advisory for the same zones): each gets its own feature,
        # as the API gives each its own CAP message. The events a segment ends alongside a
        # continuing one (the watch an UPG ends) ride along on the first, so ingest closes
        # them.
        vtecs = vtec_mod.parse_all(segment.vtec)
        raw = {vtec_mod.parse(v): v for v in segment.vtec}
        live = [v for v in vtecs if not v.is_terminal]
        ending = [v for v in vtecs if v.is_terminal]
        for n, vtec in enumerate(live or vtecs[:1]):
            if (vtec.phenomenon, vtec.significance) not in EVENTS:
                continue
            strings = [raw[vtec]] + ([raw[v] for v in ending if v != vtec] if n == 0 else [])
            key = (vtec.office, vtec.phenomenon, vtec.significance, vtec.etn)
            by_event.setdefault(key, []).append((index, segment, vtec, strings))

    features = []
    for parts in by_event.values():
        live = [part for part in parts if not part[2].is_terminal]
        index, segment, primary, strings = (live or parts)[0]
        chosen = [part[1] for part in (live or parts)]
        zones = list(dict.fromkeys(z for seg in chosen for z in seg.zones))
        expiry = max((seg.expiry for seg in chosen if seg.expiry), default=None)
        event = EVENTS[(primary.phenomenon, primary.significance)]
        ends = primary.ends or expiry
        headline = next(
            (h for h in segment.headlines if event.upper() in h.upper()), segment.headline
        )
        if not headline:
            until = f" until {_local_until(segment)}" if _local_until(segment) else ""
            office = f" by NWS {product.office_name}" if product.office_name else ""
            headline = (
                f"{event} issued {segment.issued_text or _iso(product.issued)}{until}{office}"
            )
        params = {}
        for seg in chosen:
            for name, value in seg.params.items():
                params.setdefault(name, value)
        params.update(
            {
                "VTEC": strings,
                "NWSheadline": [headline],
                "AWIPSidentifier": [product.awips_id],
                "WMOidentifier": [product.wmo] if product.wmo else [],
            }
        )
        severity, certainty, urgency = _cap_levels(primary)
        # The first event of a segment keeps the plain id (as before); others add theirs.
        first = vtec_mod.primary(vtec_mod.parse_all(segment.vtec))
        suffix = "" if first == primary else f":{primary.phenomenon}{primary.significance}"
        observed = any("OBSERVED" in (v[0] or "") for k, v in params.items() if "Detection" in k)
        features.append(
            {
                "id": f"nwws:{stanza_id}:{index}{suffix}",
                "type": "Feature",
                "geometry": _merge_polygons([seg.polygon for seg in chosen]),
                "properties": {
                    "id": f"nwws:{stanza_id}:{index}{suffix}"[:200],
                    "event": event,
                    "status": "Actual",
                    "messageType": "Alert" if primary.action == "NEW" else "Update",
                    "sent": _iso(product.issued),
                    "effective": _iso(product.issued),
                    "onset": _iso(primary.begins or product.issued),
                    "expires": _iso(expiry or ends),
                    "ends": _iso(ends),
                    "severity": severity,
                    "certainty": "Observed" if observed else certainty,
                    "urgency": urgency,
                    "headline": headline,
                    "description": _joined(seg.description for seg in chosen),
                    "instruction": _joined(seg.instruction for seg in chosen),
                    "areaDesc": _area_desc(zones),
                    "geocode": {"UGC": zones},
                    "parameters": params,
                    "references": [],
                    "senderName": f"NWS {product.office_name}".strip(),
                    "nwwsText": "\n\n$$\n\n".join(seg.text for seg in chosen)[:20000],
                },
            }
        )
    return features


def _local_until(segment):
    """'945 AM CST' from '* Until 945 AM CST.' in a new warning's bullets, or '8 PM EST'
    from a watch county notification's 'IN EFFECT UNTIL 8 PM EST THIS EVENING'."""
    match = re.search(r"\*\s*Until ([^.\n]+)", segment.description)
    if match:
        return match[1].strip()
    match = re.search(
        r"IN EFFECT\s+UNTIL\s+(\d{1,4}\s+[AP]M\s+[A-Z]{3,4})", segment.description, re.I
    )
    return " ".join(match[1].split()).upper() if match else ""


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
