"""Manual lookups from Address problems (owner request 2026-12-22): an administrator ticks
addresses the usual geocoders didn't find and sends them to another one: Geocodio or Geoapify
(free tiers, API keys in Config), Photon (OpenStreetMap, no key), or one that isn't in the
regular order (Nominatim, the local TIGER geocoder, the US Census).

What's found goes into the geocode cache (uls_geocode) like any other answer, so it's never
asked again, and the licenses filed at those addresses move there at once. A miss changes
nothing: the address keeps its place on Address problems and its usual retry schedule.

Addresses with a fix, and PO boxes, aren't sent. Geocodio and Geoapify lookups are counted
per UTC day in Redis and stop at Config's limits (their free tiers by default). Nominatim
and Photon allow one request a second, so each takes at most NOMINATIM_MAX a lookup. If a
one-at-a-time geocoder fails partway, what it found so far is kept.
"""

import logging
import time
from datetime import UTC

import httpx
from django.contrib.gis.geos import Point
from django.utils import timezone

from . import config
from .geocode import GeocoderDown
from .models import Geocode, License, Precision
from .normalize import is_po_box, key, normalized, street_line, zip5

logger = logging.getLogger(__name__)

MAX_ADDRESSES = 500  # ticked at once
GEOAPIFY_PAUSE = 0.25  # its free plan allows 5 requests a second
NOMINATIM_MAX = 100  # Nominatim and Photon: one request a second, so this many a lookup
QUOTA_KEY = "sss:uls:{}:{}"  # geocoder, UTC date
LABELS = {
    "geocodio": "Geocodio",
    "geoapify": "Geoapify",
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


def used(name):
    """Lookups a keyed geocoder has had today (UTC)."""
    try:
        return int(_redis().get(QUOTA_KEY.format(name, _today())) or 0)
    except (TypeError, ValueError):
        return 0


def left(name, cfg=None):
    cfg = cfg or config.get()
    return max(0, cfg[f"{name}_daily"] - used(name))


def _use(name, n):
    k = QUOTA_KEY.format(name, _today())
    client = _redis()
    client.incrby(k, n)
    client.expire(k, 2 * 86400)


def providers(cfg=None):
    """[(value, label)] an administrator can send ticked addresses to now."""
    from . import tiger

    cfg = cfg or config.get()
    out = []
    for name in config.KEYED:
        if config.api_key(name):
            out.append((name, f"{LABELS[name]} ({left(name, cfg):,} left today)"))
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


def _one_by_one(name, rows, lookup, pause=0):
    """Single lookups in turn: ({id: (lat, lon, matched)}, rows sent). A failure stops it,
    keeping what was found; with nothing found it's raised. pause: seconds between them."""
    matches = {}
    for n, row in enumerate(rows):
        if pause and n:
            time.sleep(pause)
        try:
            hit = lookup(*row)
        except (httpx.HTTPError, GeocoderDown, ValueError, KeyError) as exc:
            if not matches:
                why = str(exc) if isinstance(exc, GeocoderDown) else f"{name}: {type(exc).__name__}"
                raise ManualLookupError(why) from exc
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
    if provider in config.KEYED:
        api_key = config.api_key(provider)
        if not api_key:
            raise ManualLookupError(
                f"No {LABELS[provider]} API key is set (Config → FCC ULS Data)."
            )
        allowed = left(provider, cfg)
        if not allowed:
            raise ManualLookupError(
                f"Today's {LABELS[provider]} limit is used up; it resets at midnight UTC."
            )
        rows = rows[:allowed]
        if provider == "geocodio":
            try:
                matches = geocode.geocodio_batch(rows, api_key)
            finally:
                _use(provider, len(rows))
        else:
            matches, rows = _one_by_one(
                "Geoapify",
                rows,
                lambda rid, *row: geocode.geoapify_one(*row, api_key),
                pause=GEOAPIFY_PAUSE,
            )
            _use(provider, len(rows))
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
