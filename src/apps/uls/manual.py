"""Manual lookups from Address problems (owner request 2026-12-22): an administrator ticks
addresses the usual geocoders didn't find and sends them to another one, such as Geocodio
(free tier, API key in Config) or one that isn't in the regular order (Nominatim, the local
TIGER geocoder, the US Census).

What's found goes into the geocode cache (uls_geocode) like any other answer, so it's never
asked again, and the licenses filed at those addresses move there at once. A miss changes
nothing: the address keeps its place on Address problems and its usual retry schedule.

Addresses with a fix, and PO boxes, aren't sent. Geocodio lookups are counted per UTC day in
Redis and stop at Config's limit (2,500 by default, the free tier). Nominatim and Photon
(OpenStreetMap, no key) allow one request a second, so each takes at most NOMINATIM_MAX a
lookup; if one fails partway, what it found so far is kept.
"""

import logging
from datetime import UTC

import httpx
from django.contrib.gis.geos import Point
from django.utils import timezone

from . import config
from .models import Geocode, License, Precision
from .normalize import is_po_box, key, normalized, street_line, zip5

logger = logging.getLogger(__name__)

MAX_ADDRESSES = 500  # ticked at once
NOMINATIM_MAX = 100  # Nominatim and Photon: one request a second, so this many a lookup
QUOTA_KEY = "sss:uls:geocodio:{}"
LABELS = {
    "geocodio": "Geocodio",
    "tiger": "Local TIGER geocoder",
    "census": "US Census",
    "nominatim": "OpenStreetMap Nominatim",
    "photon": "Photon (OpenStreetMap, typo-tolerant)",
}


class ManualLookupError(Exception):
    pass


def _redis():
    from .jobs import _redis as client

    return client()


def _today():
    return timezone.now().astimezone(UTC).date().isoformat()


def geocodio_used():
    try:
        return int(_redis().get(QUOTA_KEY.format(_today())) or 0)
    except (TypeError, ValueError):
        return 0


def geocodio_left(cfg=None):
    cfg = cfg or config.get()
    return max(0, cfg["geocodio_daily"] - geocodio_used())


def _use_geocodio(n):
    k = QUOTA_KEY.format(_today())
    client = _redis()
    client.incrby(k, n)
    client.expire(k, 2 * 86400)


def providers(cfg=None):
    """[(value, label)] an administrator can send ticked addresses to now."""
    from . import tiger

    cfg = cfg or config.get()
    out = []
    if config.geocodio_key():
        out.append(("geocodio", f"Geocodio ({geocodio_left(cfg):,} left today)"))
    if tiger.installed() and tiger.loaded_states():
        out.append(("tiger", LABELS["tiger"]))
    out.append(("census", LABELS["census"]))
    out.append(("photon", f"{LABELS['photon']} (no key; at most {NOMINATIM_MAX})"))
    out.append(("nominatim", f"{LABELS['nominatim']} (at most {NOMINATIM_MAX})"))
    return out


def _wanted(raw_keys):
    """{norm_key: (normalized, street, city, state, zip)} and {norm_key: {raw_key}} for the
    licenses filed at these addresses, leaving out fixed addresses and PO boxes."""
    from .geocode import _fixed

    wanted, raw_for = {}, {}
    skipped = 0
    for lic in License.objects.filter(raw_key__in=raw_keys).exclude(raw_key__in=_fixed()):
        if not lic.street or lic.po_box_address or is_po_box(lic.street):
            skipped += 1
            continue
        norm = normalized(lic.street, lic.city, lic.state, lic.zip_code)
        nk = key(norm)
        wanted.setdefault(nk, (norm, street_line(lic.street), lic.city, lic.state,
                               zip5(lic.zip_code)))  # fmt: skip
        raw_for.setdefault(nk, set()).add(lic.raw_key)
    return wanted, raw_for, skipped


def _one_by_one(name, rows, lookup):
    """Single lookups in turn: ({id: (lat, lon, matched)}, rows sent). A failure stops it,
    keeping what was found; with nothing found it's raised."""
    matches = {}
    for n, row in enumerate(rows):
        try:
            hit = lookup(*row)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            if not matches:
                raise ManualLookupError(f"{name}: {type(exc).__name__}") from exc
            logger.info("Manual lookup with %s stopped: %s", name, exc)
            return matches, rows[:n]
        if hit:
            matches[row[0]] = hit
    return matches, rows


def _ask(provider, ask, wanted, cfg):
    """{norm_key: (lat, lon, matched)} from one geocoder, and how many were sent."""
    from . import geocode

    keys = list(ask)
    rows = [(str(i), *wanted[nk][1:]) for i, nk in enumerate(keys)]
    if provider == "geocodio":
        api_key = config.geocodio_key()
        if not api_key:
            raise ManualLookupError("No Geocodio API key is set (Config → FCC ULS Data).")
        left = geocodio_left(cfg)
        if not left:
            raise ManualLookupError("Today's Geocodio limit is used up; it resets at midnight UTC.")
        rows = rows[:left]
        try:
            matches = geocode.geocodio_batch(rows, api_key)
        finally:
            _use_geocodio(len(rows))
    elif provider == "census":
        matches = geocode.census_batch(rows)
    elif provider == "tiger":
        from . import tiger

        try:
            matches, _asked = tiger.geocode_batch(rows)
        except tiger.TigerError as exc:
            raise ManualLookupError(str(exc)) from exc
    elif provider == "nominatim":
        from apps.reports import geocode as single

        def one(rid, *_rest):
            hit = single.nominatim(wanted[keys[int(rid)]][0])
            return (hit[0], hit[1], "") if hit else None

        matches, rows = _one_by_one("Nominatim", rows[:NOMINATIM_MAX], one)
    elif provider == "photon":
        matches, rows = _one_by_one(
            "Photon", rows[:NOMINATIM_MAX], lambda rid, *row: geocode.photon_one(*row)
        )
    else:
        raise ManualLookupError(f"Unknown geocoder: {provider}")
    return {keys[int(rid)]: v for rid, v in matches.items()}, len(rows)


def look_up(raw_keys, provider, cfg=None, now=None):
    """Send these addresses (raw keys, every spelling) to one geocoder; cache and apply what
    it finds. Returns counts; raises ManualLookupError or geocode.GeocoderDown."""
    from . import boundaries, problems

    cfg = cfg or config.get()
    now = now or timezone.now()
    wanted, raw_for, skipped = _wanted(raw_keys)
    counts = {"provider": provider, "addresses": len(wanted), "sent": 0, "found": 0,
              "cached": 0, "skipped": skipped}  # fmt: skip
    known = {
        g.norm_key: g
        for g in Geocode.objects.filter(norm_key__in=list(wanted), location__isnull=False)
    }
    found = {nk: (g.location.y, g.location.x, g.matched, g.provider) for nk, g in known.items()}
    counts["cached"] = len(found)
    ask = [nk for nk in wanted if nk not in found]
    if ask:
        answers, counts["sent"] = _ask(provider, ask, wanted, cfg)
        counts["found"] = len(answers)
        counts["not_sent"] = len(ask) - counts["sent"]  # over Geocodio's day or Nominatim's cap
        for nk, (lat, lon, matched) in answers.items():
            Geocode.objects.update_or_create(
                norm_key=nk,
                defaults={
                    "normalized": wanted[nk][0][:250],
                    "location": Point(lon, lat, srid=4326),
                    "provider": provider,
                    "matched": matched,
                    "looked_up_at": now,
                    "retry_after": None,
                },
            )
            found[nk] = (lat, lon, matched, provider)
    for nk, (lat, lon, _matched, source) in found.items():
        License.objects.filter(raw_key__in=raw_for[nk]).update(
            location=Point(lon, lat, srid=4326),
            precision=Precision.ADDRESS,
            geocode_source=source,
            geocoded_at=now,
            geocode_due=None,
            norm_key=nk,
            area_county=None,
            area_zip=None,
        )
    if found:
        boundaries.assign()
    problems.forget_count()
    return counts
