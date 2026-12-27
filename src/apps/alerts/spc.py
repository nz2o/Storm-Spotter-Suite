"""SPC outlooks and Mesoscale Discussions (FR-57), from spc.noaa.gov (or IEM: spc_source).

Outlooks: one GeoJSON layer per product/hazard (e.g. day1otlk_cat.lyr.geojson). Each
feature is one risk area with DN (rank), LABEL ("SLGT", "0.05", "SIGN", "CIG1", "CRIT", ...),
SPC's own fill/stroke colours and ISSUE/VALID/EXPIRE times. Empty layers carry a single
DN=0 placeholder ("No Areas") with an empty GeometryCollection.

Mesoscale Discussions: the RSS feed lists current MDs; each MD page has the text in <pre>,
including a LAT...LON polygon of 8-digit pairs (36898777 = 36.89N 87.77W; a longitude
below 50 means 100 more, e.g. 0432 = 104.32W).
"""

import html
import logging
import re
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.contrib.gis.db.models import Union
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core import status

from . import spc_source
from .lsr import TZ_OFFSETS
from .models import Office, SpcProduct, Zone
from .nws import NWSError
from .offices import ensure_zone_geometries, to_multipolygon

logger = logging.getLogger(__name__)

CATEGORIES = ["TSTM", "MRGL", "SLGT", "ENH", "MDT", "HIGH"]
CATEGORY_NAMES = {
    "TSTM": "General Thunderstorms", "MRGL": "Marginal Risk", "SLGT": "Slight Risk",
    "ENH": "Enhanced Risk", "MDT": "Moderate Risk", "HIGH": "High Risk",
}  # fmt: skip

# kind -> {layer name: path under /products/}; the first layer is the primary one (its ETag
# decides whether anything changed; its metadata gives the issuance).
OUTLOOK_LAYERS = {
    "D1": {
        "cat": "outlook/day1otlk_cat",
        "torn": "outlook/day1otlk_torn",
        "hail": "outlook/day1otlk_hail",
        "wind": "outlook/day1otlk_wind",
    },
    "D2": {
        "cat": "outlook/day2otlk_cat",
        "torn": "outlook/day2otlk_torn",
        "hail": "outlook/day2otlk_hail",
        "wind": "outlook/day2otlk_wind",
    },
    "D3": {"cat": "outlook/day3otlk_cat"},
    "D48": {f"d{n}": f"exper/day4-8/day{n}prob" for n in range(4, 9)},
    "FW1": {"windrh": "fire_wx/day1fw_windrh", "dryt": "fire_wx/day1fw_dryt"},
    "FW2": {"windrh": "fire_wx/day2fw_windrh", "dryt": "fire_wx/day2fw_dryt"},
}
PAGES = {
    "D1": "/products/outlook/day1otlk.html",
    "D2": "/products/outlook/day2otlk.html",
    "D3": "/products/outlook/day3otlk.html",
    "D48": "/products/exper/day4-8/",
    "FW1": "/products/fire_wx/fwdy1.html",
    "FW2": "/products/fire_wx/fwdy2.html",
}


_INTENSITY_GROUP = re.compile(r"CIG(\d)")


def hazard_label(label):
    """What a Day 1-3 tornado / hail / wind area's LABEL means:
    ("prob", 0.05) for a probability; ("cig", 2) for a Conditional Intensity Group (SPC's
    replacement for the "SIGN" hatched area: CIG1-CIG3); ("sign", None) for the old
    significant-severe hatching; (None, None) for anything else, so a new kind of label
    is skipped rather than stopping the outlook."""
    label = (label or "").strip().upper()
    if label == "SIGN":
        return "sign", None
    match = _INTENSITY_GROUP.fullmatch(label)
    if match:
        return "cig", int(match.group(1))
    try:
        return "prob", float(label)
    except ValueError:
        return None, None


def category_rank(label):
    return CATEGORIES.index(label) if label in CATEGORIES else -1


def layer_features(layer):
    """[(properties, MultiPolygon)] for real risk areas (DN > 0, polygonal geometry)."""
    found = []
    for feature in (layer or {}).get("features", []):
        props = feature.get("properties", {})
        geometry = feature.get("geometry") or {}
        if not props.get("DN") or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        found.append((props, to_multipolygon(geometry)))
    return found


def _first_props(layer):
    features = (layer or {}).get("features", [])
    return features[0].get("properties", {}) if features else {}


# --- CWA boundaries -------------------------------------------------------------------------


def ensure_office_boundaries(nws_client):
    """Fill alerts_office.boundary for selected offices from their county zone shapes."""
    boundaries = {}
    for office in Office.objects.filter(is_selected=True):
        if office.boundary is None:
            counties = list(
                Zone.objects.filter(cwa=office.code, zone_type=Zone.ZoneType.COUNTY).values_list(
                    "ugc", flat=True
                )
            )
            if not counties:
                continue
            ensure_zone_geometries(counties, nws_client)
            merged = Zone.objects.filter(ugc__in=counties, geom__isnull=False).aggregate(
                u=Union("geom")
            )["u"]
            office.boundary = to_multipolygon(merged)
            if office.boundary is None:
                continue
            office.save(update_fields=["boundary"])
        boundaries[office.code] = office.boundary
    return boundaries


def _overlapping(geom, boundaries):
    return sorted(code for code, boundary in boundaries.items() if geom.intersects(boundary))


# --- outlooks -------------------------------------------------------------------------------


def summarize_outlook(kind, layers, boundaries):
    """(overlap_offices, max_category, details) for an outlook against the CWA boundaries."""
    offices, details = set(), {}
    if kind in ("D1", "D2", "D3"):
        per_office = {}
        for props, geom in layer_features(layers.get("cat")):
            for code in _overlapping(geom, boundaries):
                offices.add(code)
                if category_rank(props.get("LABEL")) > category_rank(per_office.get(code)):
                    per_office[code] = props["LABEL"]
        details["categories"] = per_office
        probs = {}
        for hazard in ("torn", "hail", "wind"):
            best, significant, group = None, False, 0
            for props, geom in layer_features(layers.get(hazard)):
                if not _overlapping(geom, boundaries):
                    continue
                label = props.get("LABEL", "")
                what, value = hazard_label(label)
                if what == "sign":
                    significant = True
                elif what == "cig":
                    group = max(group, value)
                elif what == "prob":
                    if best is None or value > float(best):
                        best = label
                else:
                    logger.warning("SPC %s %s: unknown label %r skipped", kind, hazard, label)
            if best or significant or group:
                probs[hazard] = {"max": best, "significant": significant, "intensity": group}
        details["probabilities"] = probs
        top = max(per_office.values(), key=category_rank, default="")
        return sorted(offices), top, details

    # Day 4-8 and fire weather: any risk area overlapping counts; report the top label.
    top_label, top_dn = "", 0
    by_layer = {}
    for name, layer in layers.items():
        for props, geom in layer_features(layer):
            hit = _overlapping(geom, boundaries)
            if not hit:
                continue
            offices.update(hit)
            label = props.get("LABEL2") or props.get("LABEL", "")
            by_layer.setdefault(name, []).append(label)
            if props["DN"] > top_dn:
                top_dn, top_label = props["DN"], props.get("LABEL", "")
    details["areas"] = by_layer
    return sorted(offices), top_label, details


def _series_key(kind, meta):
    """One Slack post per Valid period: SPC's VALID time for Day 1-3 and fire weather (each
    issuance - 06Z, 13Z, 1630Z, 20Z, 01Z - has its own), the issue date for Day 4-8. A
    re-sent / corrected product for the same Valid period updates that post."""
    if kind == "D48":
        return f"D48-{(meta.get('ISSUE_ISO') or '')[:10]}"
    return f"{kind}-{(meta.get('VALID_ISO') or meta.get('ISSUE_ISO') or '')[:16]}"


def _footprint(layers, primary):
    polygons = [p for _, geom in layer_features(layers.get(primary)) for p in geom]
    return MultiPolygon(*polygons, srid=4326) if polygons else None


def ingest_outlooks(spc_client, boundaries, kinds=None, now=None, sources=None, iem=None):
    """Fetch outlook layers; store new issuances. Returns new SpcProduct ids.

    sources: where to look, in order ("spc", "iem"; default SPC only). The next source is
    tried only when one fails, not when it says nothing has changed."""
    now = now or timezone.now()
    sources = sources or ["spc"]
    new_ids, notes, via_iem = [], [], []
    iem_allowed = None
    for kind, paths in OUTLOOK_LAYERS.items():
        if kinds and kind not in kinds:
            continue
        failures = []
        for source in sources:
            if source == "iem":
                if iem_allowed is None:  # IEM is asked at most every few minutes
                    iem_allowed = spc_source.iem_outlooks_due(now)
                if not iem_allowed:
                    failures = []  # not a failure: IEM's turn comes round shortly
                    break
                outcome = _outlook_from_iem(iem, kind, boundaries, now)
            else:
                if not spc_source.spc_outlook_due(kind, now):
                    break  # off SPC's schedule: checked hourly (an earlier failure stands)
                outcome = _outlook_from_spc(spc_client, kind, paths, boundaries, now)
            if isinstance(outcome, str):
                named = len(sources) > 1
                failures.append(
                    f"{SOURCE_NAMES.get(source, source)}: {outcome}" if named else outcome
                )
                continue
            if outcome:
                new_ids.append(outcome)
            if source == "iem" and sources[0] != "iem":
                via_iem.append(kind)
            failures = []
            break
        if failures:
            notes.append(f"{kind}: " + "; ".join(failures))
    detail = "; ".join(notes) or f"{len(new_ids)} new issuance(s)"
    if via_iem and not notes:
        detail += f"; from IEM for {', '.join(via_iem)} (SPC unavailable)"
    status.set_feed("spc:outlooks", not notes, detail[:500], now=now)
    return new_ids


SOURCE_NAMES = {"spc": "SPC", "iem": "IEM"}


def _outlook_from_spc(spc_client, kind, paths, boundaries, now):
    """A new product id, None (unchanged or already stored) or an error message."""
    primary = next(iter(paths))
    path = f"/products/{paths[primary]}.lyr.geojson"
    try:
        # The ETag is saved only once this issuance is stored (commit_etag below), so
        # a crash or a killed worker can't leave it marked as seen but never stored.
        first = spc_client.get_json(path, use_etag=True, remember=False)
    except NWSError as exc:
        return str(exc)[:200]
    if first is None:
        return None  # unchanged since last poll
    try:
        product_id = _store_outlook(spc_client, kind, paths, primary, first, boundaries, now)
    except Exception as exc:
        # One bad product mustn't stop the others. Its new ETag isn't saved, so the
        # next poll fetches it again; dropping any older one makes sure of that.
        logger.exception("SPC %s outlook could not be processed", kind)
        spc_client.forget_etag(path)
        return f"{type(exc).__name__}: {exc}"[:200]
    spc_client.commit_etag(path)
    return product_id


def _outlook_from_iem(iem, kind, boundaries, now):
    try:
        layers, mark_done = spc_source.iem_outlook(iem, kind, now)
    except NWSError as exc:
        return str(exc)[:200]
    if layers is None:
        return None
    try:
        product_id = _store_layers(kind, layers, next(iter(OUTLOOK_LAYERS[kind])), boundaries, now)
    except Exception as exc:
        logger.exception("SPC %s outlook from IEM could not be processed", kind)
        return f"{type(exc).__name__}: {exc}"[:200]
    mark_done()
    return product_id


def _store_outlook(spc_client, kind, paths, primary, first, boundaries, now):
    """Store one outlook issuance fetched from SPC; its id, or None if already stored."""
    layers = {primary: first}
    for name, path in list(paths.items())[1:]:
        try:
            layers[name] = spc_client.get_json(f"/products/{path}.lyr.geojson")
        except NWSError:
            layers[name] = None  # optional hazard layers may be missing
    return _store_layers(kind, layers, primary, boundaries, now)


def _store_layers(kind, layers, primary, boundaries, now):
    """Store one outlook issuance from its layers (from SPC or IEM); its id, or None if
    it's already stored (from either)."""
    meta = _first_props(layers.get(primary))
    issued = parse_datetime(meta.get("ISSUE_ISO") or "")
    if issued is None:
        return None
    series_key = _series_key(kind, meta)
    if SpcProduct.objects.filter(kind=kind, series_key=series_key, issued_at=issued).exists():
        return None
    offices, top, details = summarize_outlook(kind, layers, boundaries)
    product = SpcProduct.objects.create(
        kind=kind,
        series_key=series_key,
        issued_at=issued,
        valid_from=parse_datetime(meta.get("VALID_ISO") or ""),
        valid_to=parse_datetime(meta.get("EXPIRE_ISO") or ""),
        forecaster=(meta.get("FORECASTER") or "")[:100],
        geom=_footprint(layers, primary),
        overlap_offices=offices,
        max_category=top[:10],
        details=details,
        raw={name: layer for name, layer in layers.items() if layer},
        source_url=f"{settings.SPC_BASE_URL}{PAGES[kind]}",
        received_at=now,
    )
    return product.id


# --- Mesoscale Discussions ------------------------------------------------------------------

_MD_LINK = re.compile(r"/products/md/md(\d{4})\.html")
_PRE = re.compile(r"<pre>(.*?)</pre>", re.S | re.I)
_ISSUED = re.compile(
    r"^\s*(\d{3,4}) ([AP]M) ([A-Z]{3,4}) [A-Z][a-z]{2} ([A-Z][a-z]{2}) +(\d{1,2}) (\d{4})\s*$", re.M
)


def _section(text, label):
    match = re.search(rf"{label}\.\.\.(.*?)(?:\n\s*\n|$)", text, re.S)
    return " ".join(match.group(1).split()) if match else ""


def decode_latlon(block):
    """'36898777 37928764 ...' -> [(lon, lat), ...] as a closed ring."""
    points = []
    for pair in re.findall(r"\d{8}", block):
        lat = int(pair[:4]) / 100
        lon = int(pair[4:]) / 100
        if lon < 50:
            lon += 100
        points.append((-lon, lat))
    if points and points[0] != points[-1]:
        points.append(points[0])
    return points


def parse_md(page_html):
    """Fields of an MD page, or None if it doesn't look like one."""
    pre = _PRE.search(page_html)
    if not pre:
        return None
    text = html.unescape(re.sub(r"<[^>]+>", "", pre.group(1)))
    number = re.search(r"Mesoscale Discussion (\d+)", text)
    issued = _ISSUED.search(text)
    if not number or not issued:
        return None
    hhmm, ampm, tz, month, day, year = issued.groups()
    local = datetime.strptime(f"{hhmm.zfill(4)} {ampm} {month} {day} {year}", "%I%M %p %b %d %Y")
    issued_at = local.replace(
        tzinfo=dt_timezone(timedelta(hours=TZ_OFFSETS.get(tz, 0)))
    ).astimezone(UTC)

    def ddhhmm(value):
        day_, hour, minute = int(value[:2]), int(value[2:4]), int(value[4:6])
        candidate = issued_at.replace(day=1, hour=hour, minute=minute, second=0)
        if day_ < issued_at.day - 15:  # rolled into next month
            candidate = (candidate + timedelta(days=32)).replace(day=1)
        return candidate.replace(day=day_)

    valid = re.search(r"Valid (\d{6})Z - (\d{6})Z", text)
    watch = re.search(r"Probability of Watch Issuance\.\.\.(\d+) percent", text)
    latlon = re.search(r"LAT\.\.\.LON\s+((?:\d{8}\s*)+)", text)
    attn = re.search(r"ATTN\.\.\.WFO\.\.\.(.*?)(?:\n\s*\n|$)", text, re.S)
    forecasters = re.search(r"\.\.([A-Za-z/ .'-]+)\.\. \d{2}/\d{2}/\d{4}", text)
    ring = decode_latlon(latlon.group(1)) if latlon else []
    return {
        "number": int(number.group(1)),
        "issued_at": issued_at,
        "valid_from": ddhhmm(valid.group(1)) if valid else None,
        "valid_to": ddhhmm(valid.group(2)) if valid else None,
        "areas": _section(text, "Areas affected"),
        "concerning": _section(text, "Concerning"),
        "summary": _section(text, "SUMMARY"),
        "watch_probability": int(watch.group(1)) if watch else None,
        "attn_wfos": [w.strip() for w in attn.group(1).split("...") if w.strip()] if attn else [],
        "forecasters": forecasters.group(1).strip() if forecasters else "",
        "polygon": MultiPolygon(Polygon(ring), srid=4326) if len(ring) >= 4 else None,
        "text": text.strip(),
    }


def ingest_mds(spc_client, boundaries, now=None, sources=None, iem=None):
    """Store current MDs that aren't stored yet. Returns new SpcProduct ids.

    sources: where to look, in order ("spc": its RSS feed and MD pages; "iem": IEM's list
    of current MDs and their text). An MD one source couldn't give is asked of the next."""
    now = now or timezone.now()
    sources = sources or ["spc"]
    listed, failures, used = None, [], None
    for source in sources:
        try:
            listed = _md_list(source, spc_client, iem)
        except NWSError as exc:
            failures.append(f"{SOURCE_NAMES[source]}: {str(exc)[:200]}")
            continue
        used = source
        break
    if listed is None:
        status.set_feed("spc:md", False, "; ".join(failures)[:500], now=now)
        return []
    if listed == "unchanged":
        status.set_feed("spc:md", True, "Unchanged (ETag)", now=now)
        return []
    numbers, fetchers = listed
    known = set(
        SpcProduct.objects.filter(kind=SpcProduct.Kind.MD, md_number__in=numbers).values_list(
            "md_number", flat=True
        )
    )
    new_ids, missed = [], []
    for number in numbers:
        if number in known:
            continue
        product_id = None
        for fetch in fetchers(number):
            try:
                product_id = _store_md(fetch, number, boundaries, now)
            except Exception:
                logger.exception("SPC MD %s could not be processed", number)
                product_id = None
            if product_id:
                break
        if product_id == _GONE:
            continue
        if product_id:
            new_ids.append(product_id)
        else:
            missed.append(number)
    note = f"; from IEM ({failures[0]})" if used == "iem" and failures else ""
    if missed:
        # Retry them next poll: the feed's ETag isn't saved, so they're listed again.
        if used == "spc":
            spc_client.forget_etag("/products/spcmdrss.xml")
        status.set_feed(
            "spc:md",
            False,
            f"{len(new_ids)} new; couldn't read MD {', '.join(map(str, missed))} (retrying)" + note,
            now=now,
        )
        return new_ids
    if used == "spc":
        spc_client.commit_etag("/products/spcmdrss.xml")
    status.set_feed(
        "spc:md", True, f"{len(numbers)} current, {len(new_ids)} new{note}"[:500], now=now
    )
    return new_ids


def _md_list(source, spc_client, iem):
    """("unchanged") or (MD numbers, fetchers(number) -> [page fetchers, in order])."""
    if source == "iem":
        product_ids = spc_source.iem_mds(iem)
        return sorted(product_ids), lambda n: [lambda: spc_source.iem_md_page(iem, product_ids[n])]
    # ETag saved only when every listed MD was stored (or is gone), as for outlooks.
    feed = spc_client.get_text("/products/spcmdrss.xml", use_etag=True, remember=False)
    if feed is None:
        return "unchanged"
    numbers = sorted({int(n) for n in _MD_LINK.findall(feed)})
    later = {}

    def iem_page(n):
        if "ids" not in later:  # IEM's list, asked once per poll and only if needed
            later["ids"] = spc_source.iem_mds(iem)
        if n not in later["ids"]:
            raise NWSError(f"IEM doesn't list MD {n}")
        return spc_source.iem_md_page(iem, later["ids"][n])

    def fetchers(n):
        out = [lambda: spc_client.get_text(f"/products/md/md{n:04d}.html")]
        if iem is not None:
            out.append(lambda: iem_page(n))
        return out

    return numbers, fetchers


_GONE = "gone"


def store_md_text(text, boundaries, now=None):
    """Store an MD pushed by NWWS-OI (the SWOMCD text product), unless it's stored already.
    Returns the new SpcProduct id, or None."""
    now = now or timezone.now()
    page = f"<pre>{html.escape(text or '')}</pre>"
    md = parse_md(page)
    if md is None:
        logger.warning("NWWS-OI SWOMCD could not be parsed")
        return None
    number = md["number"]
    if SpcProduct.objects.filter(kind=SpcProduct.Kind.MD, md_number=number).exists():
        return None  # the poll got it first
    product_id = _store_md(lambda: page, number, boundaries, now)
    return product_id if product_id and product_id != _GONE else None


def _store_md(fetch, number, boundaries, now):
    """Fetch (fetch() gives the page), parse and store one MD: its id; _GONE if SPC no
    longer has the page (404, not worth retrying); None if it couldn't be fetched or read
    this time."""
    try:
        md = parse_md(fetch())
    except NWSError as exc:
        logger.warning("Could not fetch SPC MD %s: %s", number, exc)
        return _GONE if getattr(exc, "status_code", None) == 404 else None
    if md is None:
        logger.warning("Could not parse SPC MD %s", number)
        return None
    if md["polygon"] is not None:
        offices = _overlapping(md["polygon"], boundaries)
    else:
        offices = sorted(set(md["attn_wfos"]) & set(boundaries))
    with transaction.atomic():
        product = SpcProduct.objects.create(
            kind=SpcProduct.Kind.MD,
            series_key=f"MD-{md['number']}",
            issued_at=md["issued_at"],
            valid_from=md["valid_from"],
            valid_to=md["valid_to"],
            md_number=md["number"],
            forecaster=md["forecasters"][:100],
            geom=md["polygon"],
            overlap_offices=offices,
            max_category="",
            details={
                k: md[k]
                for k in ("areas", "concerning", "summary", "watch_probability", "attn_wfos")
            },
            raw={"text": md["text"]},
            source_url=f"{settings.SPC_BASE_URL}/products/md/md{number:04d}.html",
            received_at=now,
        )
    return product.id


def current_products(now=None):
    """Latest issuance of each SPC series that is still valid (for "post all active")."""
    now = now or timezone.now()
    latest = {}
    for product in SpcProduct.objects.filter(valid_to__gt=now).order_by("issued_at"):
        latest[(product.kind, product.series_key)] = product
    return list(latest.values())
