"""Spotter Network positions for the people layer, read from the site's own copy of the
Spotter Network placefile (Config → Placefiles): never fetched from Spotter Network here.
Looking at the layer only marks that placefile as wanted, so it's refreshed at its own
refresh time, as it is while anyone has it turned on (apps.placefiles.demand).

Each spotter is an icon whose hover text reads like:

    Reported By: Jane Doe
    Mobile
    2026-12-18 13:45:02 UTC
    Email: jane@example.com
    Phone: 555-555-1234
    Ham: KD4ABC
    Note: …

Feeds without a spotter's details (the public feed) have only the name, or a callsign as
the name. The time can be a time of day only; then it's the latest such time not after the
copy was fetched.
"""

import re
from datetime import UTC, datetime, timedelta

from django.db.models import Q

CALLSIGN = re.compile(r"\b([AKNW][A-Z]?\d[A-Z]{1,3}|[A-Z]{4}\d{3}|[A-Z]{3}\d{4})\b")
_FIELD = re.compile(r"^\s*([A-Za-z ]+?)\s*:\s*(.*?)\s*$")
_STAMP = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2}(?::\d{2})?)")
_CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(?:UTC|Z)\b", re.IGNORECASE)
NAME_KEYS = ("reported by", "name", "spotter")
CALL_KEYS = ("ham", "callsign", "call", "amateur", "ham call", "gmrs")


def placefile(cfg):
    """The Spotter Network placefile: Config's choice, else the site-wide live one whose
    address is Spotter Network's."""
    from apps.placefiles.models import Placefile

    site = Placefile.objects.filter(owner__isnull=True, kind="url", is_enabled=True)
    if cfg.get("sn_placefile"):
        return site.filter(pk=cfg["sn_placefile"]).first()
    return site.filter(Q(url__icontains="spotternetwork") | Q(name__icontains="spotter network")
                       | Q(name__icontains="spotternetwork")).order_by("id").first()  # fmt: skip


def _time(text, fetched):
    found = _STAMP.search(text)
    if found:
        try:
            when = datetime.fromisoformat(f"{found.group(1)}T{found.group(2)}")
        except ValueError:
            return None
        return when.replace(tzinfo=UTC)
    found = _CLOCK.search(text)
    if found and fetched:
        h, m, s = int(found.group(1)), int(found.group(2)), int(found.group(3) or 0)
        if h > 23 or m > 59 or s > 59:
            return None
        base = fetched.astimezone(UTC)
        when = base.replace(hour=h, minute=m, second=s, microsecond=0)
        if when > base + timedelta(minutes=1):
            when -= timedelta(days=1)
        return when
    return None


def digits(phone):
    """The last 10 digits of a phone number (US numbers, with or without +1)."""
    only = re.sub(r"\D", "", phone or "")
    return only[-10:] if len(only) >= 10 else ""


def parse_hover(hover, fetched=None):
    """{name, email, phone, callsign, at} from one spotter's hover text."""
    out = {"name": "", "email": "", "phone": "", "callsign": "", "at": None}
    lines = [x for x in (hover or "").splitlines() if x.strip()]
    for line in lines:
        found = _FIELD.match(line)
        if not found:
            continue
        key, value = found.group(1).strip().lower(), found.group(2)
        if key in NAME_KEYS and not out["name"]:
            out["name"] = value[:80]
        elif key == "email" and "@" in value:
            out["email"] = value.strip().lower()[:254]
        elif key in ("phone", "cell", "mobile phone"):
            out["phone"] = digits(value)
        elif key in CALL_KEYS:
            call = CALLSIGN.search(value.upper())
            if call:
                out["callsign"] = call.group(1)
    if not out["name"] and lines and not _FIELD.match(lines[0]):
        out["name"] = lines[0].strip()[:80]
    if not out["callsign"]:
        # A callsign as (or in) the name: "KD4ABC", "Jane Doe KD4ABC".
        call = CALLSIGN.search(out["name"].upper())
        if call:
            out["callsign"] = call.group(1)
            rest = re.sub(rf"\b{call.group(1)}\b", "", out["name"], flags=re.IGNORECASE)
            out["name"] = re.sub(r"\s+", " ", rest).strip(" -,()")
    out["at"] = _time(hover or "", fetched)
    return out


def spotters(cfg, since):
    """[{name, email, phone, callsign, lat, lon, at}] from the stored copy, newest first,
    each reported at or after `since` (one per spotter). [] without a placefile or copy."""
    pf = placefile(cfg)
    if pf is None:
        return []
    from apps.placefiles import demand

    demand.mark(pf.pk, pf.refresh_seconds)  # keep it refreshed while the layer is used
    if pf.fetched_at is None:
        return []
    items = (pf.parsed or {}).get("items") or []
    labels = {}
    for item in items:  # a name drawn beside the icon (Text: in the same Object)
        if item.get("type") == "text" and item.get("object") and item.get("text"):
            labels.setdefault(tuple(item["object"]), item["text"])
    found = {}
    for item in items:
        if item.get("type") != "icon":
            continue
        where = item.get("object") or item.get("at")
        if not where or len(where) != 2:
            continue
        info = parse_hover(item.get("hover", ""), pf.fetched_at)
        if not info["name"] and not info["callsign"]:
            label = labels.get(tuple(where), "")
            info = parse_hover(label, pf.fetched_at) | {"at": info["at"]}
        if not info["name"] and not info["callsign"]:
            continue
        info["at"] = info["at"] or pf.fetched_at
        if info["at"] < since:
            continue
        info["lat"], info["lon"] = float(where[0]), float(where[1])
        key = info["callsign"] or info["email"] or info["name"].lower()
        if key not in found or info["at"] > found[key]["at"]:
            found[key] = info
    return sorted(found.values(), key=lambda x: x["at"], reverse=True)
