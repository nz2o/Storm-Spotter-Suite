"""Hazardous Weather Outlooks and Area Hydrologic Discussions for the map and home page
(FR-121, FR-122).

- Graphical HWO (GHWO): weather.gov's per-office risk table, the main source. For each
  hazard and each of the next 7 days, the highest risk level (0-4) in the office's area and
  a risk map. Read from www.weather.gov/source/<office>/ghwo/chicklet.json (and
  legend.json, which names each level), the same files weather.gov/ghwo?wfo=<office> uses.
  Nearly every office publishes one; offices such as BMX stopped issuing the text HWO in
  autumn 2025 and publish only this.
- Text HWO: each office's own text outlook where it still issues one (stored by
  lsr.ingest_text_products, newest only; about 40 offices on 2026-12-12).
- AHD: the National Water Center's flood discussions (AHDNWC), much like an SPC mesoscale
  discussion for flooding. They carry no area shape in the API; each names the forecast
  offices it concerns on its ATTN...WFO line, and that ties it to the selected offices.

Shown while fresh: an HWO for HWO_HOURS after issue (offices reissue at least daily), an
AHD for AHD_HOURS (they cover the next several hours).
"""

import logging
import re
from datetime import timedelta

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core import status

from .models import GraphicalOutlook, Office, TextProduct

logger = logging.getLogger(__name__)

HWO_HOURS = 36
GHWO_HOURS = 48  # a graphical outlook older than this isn't shown
# weather.gov's page leaves these two out (they're parts of the severe thunderstorm risk).
GHWO_SKIP = {"Thunderstorm Wind Risk", "Hail Risk"}
AHD_HOURS = 12
AHD_LOCATION = "NWC"
AHD_LOOKBACK_HOURS = 24

_ATTN_WFO = re.compile(r"^ATTN\.{3}WFO\.{3}(?P<codes>[A-Z0-9.]+)", re.MULTILINE)


def attn_offices(text):
    """Office codes on an ATTN...WFO...BMX...HUN line, in order, without repeats."""
    codes = []
    for match in _ATTN_WFO.finditer(text or ""):
        for code in match.group("codes").split("..."):
            code = code.strip(".")
            if re.fullmatch(r"[A-Z]{3}", code) and code not in codes:
                codes.append(code)
    return codes


def ingest_ahd(client, now=None):
    """New AHDs from the National Water Center (last AHD_LOOKBACK_HOURS) -> new ids."""
    now = now or timezone.now()
    feed = f"ahd:{AHD_LOCATION}"
    new_ids = []
    try:
        listing = client.get_json(f"/products/types/AHD/locations/{AHD_LOCATION}", use_etag=True)
        if listing is None:
            status.set_feed(feed, True, "Unchanged (ETag)", now=now)
            return []
        items = listing.get("@graph", [])
        cutoff = now - timedelta(hours=AHD_LOOKBACK_HOURS)
        recent = [i for i in items if parse_datetime(i["issuanceTime"]) >= cutoff]
        known = set(
            TextProduct.objects.filter(product_id__in=[i["id"] for i in recent]).values_list(
                "product_id", flat=True
            )
        )
        from .lsr import _pushed

        for item in sorted(recent, key=lambda i: i["issuanceTime"]):
            if item["id"] in known or _pushed(item, "AHD", None):
                continue
            data = client.get_json(f"/products/{item['id']}")
            text = data.get("productText") or ""
            product = TextProduct.objects.create(
                product_id=data["id"],
                product_type="AHD",
                office=None,
                attn_offices=attn_offices(text),
                issued_at=parse_datetime(data["issuanceTime"]),
                product_text=text,
                received_at=now,
            )
            new_ids.append(product.id)
        note = f"{len(recent)} in the last {AHD_LOOKBACK_HOURS} h" if recent else "None recently"
        status.set_feed(feed, True, note, now=now)
    except Exception as exc:
        logger.exception("AHD ingest failed")
        status.set_feed(feed, False, str(exc)[:200], now=now)
    return new_ids


def _level_names(legend):
    """{hazard name: {colour: (level, definition)}} from weather.gov's legend.json."""
    out = {}
    for hazard in (legend or {}).get("hazards", []):
        colours = {}
        for key, item in (hazard.get("category") or {}).items():
            try:
                level = int(item.get("levelName", key))
            except (TypeError, ValueError):
                continue
            colours[str(item.get("color", "")).lower()] = (level, item.get("definition", ""))
        out[hazard.get("name", "")] = colours
    return out


def _period_label(index, period):
    """ "Today" / "Tonight" / "Overnight" for the first period, else the short weekday."""
    if index == 0:
        start = (period.get("validStartTime") or "").upper()
        match = re.match(r"(\d{1,2}):\d\d\s*([AP]M)", start)
        if match:
            hour = int(match.group(1)) % 12 + (12 if match.group(2) == "PM" else 0)
            return "Tonight" if hour >= 16 else ("Overnight" if hour < 5 else "Today")
        return "Today"
    return (period.get("date") or "")[:3]


def parse_ghwo(chicklet, legend, web_base):
    """(generated_at, hazards) from weather.gov's chicklet.json and legend.json."""
    levels = _level_names(legend)
    generated = parse_datetime(chicklet.get("generation_time") or "")
    hazards = []
    for hazard in chicklet.get("hazards", []):
        name = hazard.get("name", "")
        if name in GHWO_SKIP:
            continue
        colours = levels.get(name, {})
        days = []
        periods = hazard.get("periods") or {}
        keys = sorted(periods, key=lambda k: int(re.sub(r"\D", "", k) or 0))
        for i, key in enumerate(keys):
            period = periods[key]
            colour = str(period.get("color", "")).lower()
            level, definition = colours.get(colour, (None, ""))
            image = period.get("imagePath") or ""
            if image.startswith("/"):
                image = web_base + image
            days.append(
                {
                    "label": _period_label(i, period),
                    "date": period.get("date", ""),
                    "level": level,
                    "color": period.get("color", ""),
                    "definition": definition,
                    "image": image if image.startswith("https://") else "",
                }
            )
        hazards.append({"name": name, "days": days})
    return generated, hazards


def ingest_ghwo(client, now=None):
    """Each selected office's Graphical HWO -> how many changed. An office that doesn't
    publish one (HTTP 404) is noted on Status, not an error."""
    from .nws import NWSError

    now = now or timezone.now()
    changed = 0
    for office in Office.objects.filter(is_selected=True):
        feed = f"ghwo:{office.code}"
        code = office.code.lower()
        base = f"/source/{code}/ghwo"
        try:
            chicklet = client.get_json(f"{base}/chicklet.json", use_etag=True, remember=False)
            stored = GraphicalOutlook.objects.filter(office=office).first()
            if chicklet is None and stored is not None:
                stored.fetched_at = now
                stored.save(update_fields=["fetched_at"])
                status.set_feed(feed, True, "Unchanged (ETag)", now=now)
                continue
            if chicklet is None:  # 304 but nothing stored: fetch it whole
                client.forget_etag(f"{base}/chicklet.json")
                chicklet = client.get_json(f"{base}/chicklet.json")
            legend = client.get_json(f"{base}/legend.json")
            generated, hazards = parse_ghwo(chicklet, legend, client.base_url)
            if generated is None or not hazards:
                raise ValueError("No generation time or hazards in chicklet.json")
            GraphicalOutlook.objects.update_or_create(
                office=office,
                defaults={"generated_at": generated, "hazards": hazards, "legend": legend,
                          "fetched_at": now},
            )  # fmt: skip
            client.commit_etag(f"{base}/chicklet.json")
            changed += 1
            status.set_feed(feed, True, f"Generated {generated:%Y-%m-%d %H:%M}Z", now=now)
        except NWSError as exc:
            if exc.status_code == 404:
                status.set_feed(feed, True, "This office publishes no graphical outlook", now=now)
            else:
                logger.warning("Graphical HWO fetch failed for %s: %s", office.code, exc)
                status.set_feed(feed, False, str(exc)[:200], now=now)
        except Exception as exc:
            logger.exception("Graphical HWO failed for %s", office.code)
            status.set_feed(feed, False, str(exc)[:200], now=now)
    return changed


def ghwo_summary(outlook, days=3):
    """{top, color, notable: [(label, hazard, level, definition)]}: risks of level 1+ in the
    first `days` periods, highest first, and the highest level and its colour."""
    notable = []
    top, color = 0, ""
    for hazard in outlook.hazards:
        for i, day in enumerate(hazard["days"][:days]):
            level = day.get("level") or 0
            if level >= 1:
                notable.append((i, day["label"], hazard["name"].replace(" Risk", ""), level,
                                day.get("definition", "")))  # fmt: skip
            if level > top:
                top, color = level, day.get("color", "")
    notable.sort(key=lambda n: (n[0], -n[3]))
    return {"top": top, "color": color, "notable": [n[1:] for n in notable]}


# --- reading them ---------------------------------------------------------------------------


def _body(text):
    """The product text with Unix line ends."""
    return (text or "").replace("\r\n", "\n")


def _paragraph_after(text, pattern):
    """The text after a heading (regex) up to the next blank line, on one line."""
    match = re.search(pattern, text, re.MULTILINE | re.IGNORECASE)
    if not match:
        return ""
    rest = text[match.end() :]
    para = re.split(r"\n\s*\n", rest.lstrip("\n"), maxsplit=1)[0]
    return " ".join(para.split())


def hwo_summary(text):
    """{headline, day_one, spotter, days_two_seven} from an HWO (each "" if absent)."""
    text = _body(text)
    headlines = re.findall(r"^\.\.\.(.+?)\.\.\.\s*$", text, re.MULTILINE)
    day_one = _paragraph_after(text, r"^\.DAY ONE\.\.\..*$")
    spotter = _paragraph_after(
        text, r"^SPOTTER (?:AND EMERGENCY MANAGEMENT ACTION|INFORMATION) STATEMENT\.\.\.\s*"
    )
    later = _paragraph_after(text, r"^\.DAYS TWO THROUGH SEVEN\.\.\..*$")
    if not later:  # some offices put the summary straight after the heading on its own line
        later = _paragraph_after(text, r"^\.DAYS TWO THROUGH SEVEN.*$")
    return {
        "headline": " / ".join(h.strip().title() for h in headlines[:2]),
        "day_one": day_one[:400],
        "spotter": spotter[:200],
        "days_two_seven": later[:400],
    }


_AHD_FIELD = r"^{name}:\s*(?P<value>.*(?:\n(?![A-Z][A-Z /]+:|\s*$).*)*)"


def _ahd_field(text, name):
    match = re.search(_AHD_FIELD.format(name=name), text, re.MULTILINE)
    return " ".join(match.group("value").split()) if match else ""


def ahd_summary(text):
    """{number, impacts, where, when} from an AHD."""
    text = _body(text)
    number = re.search(r"Area Hydrologic(?:al)? Discussion\s*#\s*(\d+)", text, re.IGNORECASE)
    return {
        "number": int(number.group(1)) if number else None,
        "impacts": _ahd_field(text, "POTENTIAL IMPACTS")[:300],
        "where": _ahd_field(text, "WHERE")[:200],
        "when": _ahd_field(text, "WHEN")[:120],
    }


def current(now=None):
    """What's fresh for each selected office, primary first: [{office, ghwo, ghwo_summary,
    hwo, hwo_summary, ahds: [(TextProduct, summary)]}]."""
    now = now or timezone.now()
    offices = list(Office.objects.filter(is_selected=True).order_by("-is_primary", "code"))
    codes = [o.code for o in offices]
    hwos = {}
    for product in TextProduct.objects.filter(
        product_type="HWO", office_id__in=codes, issued_at__gte=now - timedelta(hours=HWO_HOURS)
    ).order_by("issued_at"):
        hwos[product.office_id] = product  # newest wins
    graphical = {
        g.office_id: g
        for g in GraphicalOutlook.objects.filter(
            office_id__in=codes, generated_at__gte=now - timedelta(hours=GHWO_HOURS)
        )
    }
    ahds = list(
        TextProduct.objects.filter(
            product_type="AHD",
            attn_offices__overlap=codes,
            issued_at__gte=now - timedelta(hours=AHD_HOURS),
        ).order_by("-issued_at")
    )
    out = []
    for office in offices:
        hwo = hwos.get(office.code)
        ghwo = graphical.get(office.code)
        out.append(
            {
                "office": office,
                "ghwo": ghwo,
                "ghwo_summary": ghwo_summary(ghwo) if ghwo else None,
                "hwo": hwo,
                "hwo_summary": hwo_summary(hwo.product_text) if hwo else None,
                "ahds": [
                    (a, ahd_summary(a.product_text)) for a in ahds if office.code in a.attn_offices
                ],
            }
        )
    return out
