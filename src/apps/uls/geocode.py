"""Locating licensees for the map (FR-25), as cheaply as possible:

1. An administrator's fix for that address as filed (AddressOverride, by raw_key): a pin, a
   corrected address, the ZIP centre, or off the map.
2. The geocode cache (Geocode, by norm_key): an address found before is never looked up
   again; one that wasn't is retried only after Config's retry period.
3. The local TIGER geocoder, when installed and chosen (apps.uls.tiger): addresses in the
   states it has loaded, looked up in this stack's own database.
   Then the US Census batch geocoder: up to 10,000 addresses a request (its misses only,
   with "tiger,census").
4. OpenStreetMap Nominatim, for Census misses only, a few hundred a run (it allows one
   request a second).
5. The ZIP code centre (core_zip_centroid), marked approximate; failing that, not found.
   Those are listed under Address problems for a fix.

PO boxes (however they're written: is_po_box) are never sent to a geocoder: they go straight
to their ZIP centre, and aren't listed as problems unless their ZIP has no centre.

Only licenses in the chosen states (or all, if set) whose geocode_due has come are done, in
chunks, until the run's time budget is used; the rest wait for the next run.
"""

import csv
import io
import logging
import time
from datetime import timedelta

import httpx
from django.conf import settings
from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.core import upstream
from apps.core.models import ZipCentroid

from . import config
from .models import AddressOverride, Geocode, License, Precision
from .normalize import is_po_box, key, normalized, street_line, zip5

logger = logging.getLogger(__name__)

# Smaller chunks: progress shows sooner and Stop takes effect sooner (it's checked between
# chunks); a Census batch of 2,000 takes about a minute.
CHUNK = 2000
CENSUS_TIMEOUT = httpx.Timeout(30, read=300)
FIELDS = [
    "location", "precision", "geocode_source", "geocoded_at", "geocode_due", "norm_key",
    "area_county", "area_zip",
]  # fmt: skip


class GeocoderDown(Exception):
    pass


def census_batch(rows):
    """rows: [(id, street, city, state, zip)] -> {id: (lat, lon, matched)} for matches.
    Raises GeocoderDown if the service can't be used right now."""
    if not rows:
        return {}
    url = f"{settings.GEOCODER_CENSUS_URL}/geocoder/locations/addressbatch"
    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise GeocoderDown(f"{host} is cooling down after a rate limit")
    body = io.StringIO()
    csv.writer(body).writerows(rows)
    try:
        response = httpx.post(
            url,
            data={"benchmark": "Public_AR_Current"},
            files={"addressFile": ("addresses.csv", body.getvalue().encode(), "text/csv")},
            headers={"User-Agent": f"storm-spotter-suite (+{settings.PUBLIC_BASE_URL})"},
            timeout=CENSUS_TIMEOUT,
        )
    except httpx.TransportError as exc:
        upstream.record(host, "timeout", detail="uls geocode")
        raise GeocoderDown(f"US Census geocoder: {type(exc).__name__}") from exc
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail="uls geocode",
    )
    if response.status_code != 200:
        raise GeocoderDown(f"US Census geocoder: HTTP {response.status_code}")
    found = {}
    for rec in csv.reader(io.StringIO(response.text)):
        if len(rec) >= 6 and rec[2] == "Match":
            try:
                lon, lat = (float(v) for v in rec[5].split(","))
            except ValueError:
                continue
            found[rec[0]] = (lat, lon, rec[4][:250])
    return found


# Geocodio answers kept: on the parcel, or interpolated along the street. "place", "county"
# and the like are no better than the ZIP centre.
GEOCODIO_TYPES = {
    "rooftop", "point", "range_interpolation", "nearest_rooftop_match", "intersection",
    "street_center",
}  # fmt: skip
GEOCODIO_MIN_ACCURACY = 0.8
GEOCODIO_TIMEOUT = httpx.Timeout(30, read=600)


def geocodio_batch(rows, api_key):
    """rows: [(id, street, city, state, zip)] -> {id: (lat, lon, matched)} for good matches,
    from Geocodio's batch endpoint (one request, answers in order). Raises GeocoderDown."""
    if not rows:
        return {}
    url = f"{settings.GEOCODER_GEOCODIO_URL}/geocode"
    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise GeocoderDown(f"{host} is cooling down after a rate limit")
    body = [f"{street}, {city}, {state} {z}".strip() for _id, street, city, state, z in rows]
    try:
        response = httpx.post(
            url,
            json=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "User-Agent": f"storm-spotter-suite (+{settings.PUBLIC_BASE_URL})",
            },
            timeout=GEOCODIO_TIMEOUT,
        )
    except httpx.TransportError as exc:
        upstream.record(host, "timeout", detail="uls manual lookup")
        raise GeocoderDown(f"Geocodio: {type(exc).__name__}") from exc
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail="uls manual lookup",
    )
    if response.status_code != 200:
        try:
            why = str(response.json().get("error") or "")[:160]
        except ValueError:
            why = ""
        raise GeocoderDown(f"Geocodio: HTTP {response.status_code}" + (f": {why}" if why else ""))
    try:
        results = response.json().get("results") or []
    except ValueError as exc:
        raise GeocoderDown("Geocodio: the answer wasn't JSON") from exc
    found = {}
    for row, item in zip(rows, results, strict=False):
        best = ((item or {}).get("response") or {}).get("results") or []
        if not best:
            continue
        best = best[0]
        loc = best.get("location") or {}
        if (
            best.get("accuracy_type") in GEOCODIO_TYPES
            and (best.get("accuracy") or 0) >= GEOCODIO_MIN_ACCURACY
            and loc.get("lat") is not None
            and loc.get("lng") is not None
        ):
            found[row[0]] = (float(loc["lat"]), float(loc["lng"]),
                             str(best.get("formatted_address") or "")[:250])  # fmt: skip
    return found


GEOAPIFY_MIN_CONFIDENCE = 0.8
GEOAPIFY_TIMEOUT = httpx.Timeout(10, read=30)


def geoapify_one(street, city, state, zip_code, api_key):
    """(lat, lon, matched) for a building-level US match from Geoapify, else None. Raises
    GeocoderDown (a bad key, the day's credits used, the service down). The key goes in the
    query string (Geoapify takes it no other way), so it's never put in an error message."""
    url = f"{settings.GEOCODER_GEOAPIFY_URL}/geocode/search"
    host = httpx.URL(url).host
    if upstream.cooldown_remaining(host):
        raise GeocoderDown(f"{host} is cooling down after a rate limit")
    params = {
        "text": f"{street}, {city}, {state} {zip_code}".strip(),
        "filter": "countrycode:us",
        "format": "json",
        "limit": 1,
        "apiKey": api_key,
    }
    try:
        response = httpx.get(
            url,
            params=params,
            headers={"User-Agent": f"storm-spotter-suite (+{settings.PUBLIC_BASE_URL})"},
            timeout=GEOAPIFY_TIMEOUT,
        )
    except httpx.TransportError as exc:
        upstream.record(host, "timeout", detail="uls manual lookup")
        raise GeocoderDown(f"Geoapify: {type(exc).__name__}") from None
    upstream.record(
        host,
        upstream.outcome_for_status(response.status_code),
        retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
        detail="uls manual lookup",
    )
    if response.status_code != 200:
        try:
            why = str(response.json().get("message") or "")[:160].replace(api_key, "…")
        except ValueError:
            why = ""
        raise GeocoderDown(f"Geoapify: HTTP {response.status_code}" + (f": {why}" if why else ""))
    try:
        results = response.json().get("results") or []
    except ValueError:
        raise GeocoderDown("Geoapify: the answer wasn't JSON") from None
    for r in results:
        rank = r.get("rank") or {}
        if r.get("result_type") != "building" or (rank.get("confidence") or 0) < (
            GEOAPIFY_MIN_CONFIDENCE
        ):
            continue  # a street, a town or a ZIP: no better than the ZIP centre
        if (r.get("country_code") or "us").lower() != "us" or r.get("lat") is None:
            continue
        if zip_code and r.get("postcode") and not str(r["postcode"]).startswith(zip_code[:3]):
            continue
        return float(r["lat"]), float(r["lon"]), str(r.get("formatted") or "")[:250]
    return None


def _photon_turn():
    """At most one Photon request a second across all workers (its public server asks for
    fair use)."""
    import redis

    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3)
        for _ in range(30):
            if client.set("sss:geocode:photon", "1", nx=True, px=1100):
                return
            time.sleep(0.2)
    except redis.RedisError:
        time.sleep(1.1)


def photon_one(street, city, state, zip_code):
    """(lat, lon, matched) for a house-level US match from Photon, else None. Photon
    searches OpenStreetMap like Nominatim but forgives typos and loose spellings.
    Raises httpx.HTTPError."""
    from apps.reports.geocode import _get

    _photon_turn()
    data = _get(
        f"{settings.GEOCODER_PHOTON_URL}/api",
        {"q": f"{street}, {city}, {state} {zip_code}".strip(), "limit": 1, "layer": "house"},
    )
    for feature in (data or {}).get("features") or []:
        p = feature.get("properties") or {}
        coords = (feature.get("geometry") or {}).get("coordinates") or []
        if p.get("countrycode", "").upper() != "US" or len(coords) != 2:
            continue
        if not p.get("housenumber"):
            continue  # a street or a town: no better than the ZIP centre
        if zip_code and p.get("postcode") and not p["postcode"].startswith(zip_code[:3]):
            continue  # another place with that street name
        matched = " ".join(
            str(p.get(k) or "") for k in ("housenumber", "street", "city", "state", "postcode")
        )
        return float(coords[1]), float(coords[0]), " ".join(matched.split())[:250]
    return None


def lookup_one(text):
    """One typed address (an administrator's correction): (lat, lon, provider) or None,
    from the cache or the configured geocoders (single lookups)."""
    from apps.reports import geocode as single

    norm = street_line(text)
    if not norm:
        return None
    nk = key(norm)
    hit = Geocode.objects.filter(norm_key=nk, location__isnull=False).first()
    if hit:
        return hit.location.y, hit.location.x, hit.provider
    now = timezone.now()
    for name in config.geocoders():
        try:
            if name == "tiger":
                from . import tiger

                found = tiger.lookup_one(text)
            else:
                found = single.census(text) if name == "census" else single.nominatim(text)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.info("ULS correction lookup with %s failed: %s", name, exc)
            continue
        if found:
            Geocode.objects.update_or_create(
                norm_key=nk,
                defaults={
                    "normalized": norm[:250],
                    "location": Point(found[1], found[0], srid=4326),
                    "provider": name,
                    "matched": "",
                    "looked_up_at": now,
                    "retry_after": None,
                },
            )
            return found[0], found[1], name
    return None


class Pass:
    """One geocoding run's state and counts."""

    def __init__(self, cfg, now, budget, should_stop=None):
        self.should_stop = should_stop
        self.stopped = False
        self.cfg = cfg
        self.now = now
        self.deadline = time.monotonic() + budget
        self.geocoders = config.geocoders(cfg)
        self.nominatim_left = config.NOMINATIM_PER_RUN
        self.census_down = False
        self.tiger_down = False
        retry = cfg["retry_days"]
        self.retry_after = now + timedelta(days=retry) if retry else None
        self.counts = {
            "done": 0, "overrides": 0, "cache": 0, "tiger_sent": 0, "tiger_found": 0,
            "census_sent": 0, "census_found": 0,
            "nominatim_sent": 0, "nominatim_found": 0, "zip": 0, "not_found": 0,
            "po_box": 0, "hidden": 0, "errors": 0,
        }  # fmt: skip
        self.errors = []

    def halted(self):
        """A geocoder this run depends on is down: Census (when chosen), or TIGER when it's
        the only one (with Census after it, Census carries on alone)."""
        return self.census_down or (self.tiger_down and "census" not in self.geocoders)

    def out_of_time(self):
        """Time's up, or an administrator pressed Stop."""
        if self.should_stop is not None and self.should_stop():
            self.stopped = True
            return True
        return time.monotonic() >= self.deadline

    def _set(self, lic, location, precision, source, due=None):
        if location != lic.location:  # its county and ZIP area are worked out again
            lic.area_county = lic.area_zip = None
        lic.location = location
        lic.precision = precision
        lic.geocode_source = source
        lic.geocoded_at = self.now
        lic.geocode_due = due
        self.counts["done"] += 1

    def _zip(self, lic, zips, source, due=None):
        point = zips.get(zip5(lic.zip_code))
        if point is not None:
            self._set(lic, point, Precision.ZIP, source, due)
            self.counts["zip"] += 1
        else:
            self._set(lic, None, Precision.NONE, source, due)
            self.counts["not_found"] += 1

    def _correct(self, lic, fix, zips):
        norm = street_line(fix.corrected)
        lic.norm_key = key(norm)
        hit = Geocode.objects.filter(norm_key=lic.norm_key, location__isnull=False).first()
        if hit is not None:
            self._set(lic, hit.location, Precision.ADDRESS, "override")
            return
        found = lookup_one(fix.corrected) if self.geocoders else None
        if found:
            self._set(lic, Point(found[1], found[0], srid=4326), Precision.ADDRESS, "override")
        else:  # not found either: the ZIP centre, and no retrying (the fix is the answer)
            self._zip(lic, zips, "override")
            self.counts["errors"] += 1
            self.errors.append(f"A corrected address wasn't found: {fix.corrected[:80]}")

    def chunk(self, licenses):
        zips = {
            z.zip_code: z.location
            for z in ZipCentroid.objects.filter(zip_code__in={zip5(x.zip_code) for x in licenses})
        }
        overrides = {
            o.raw_key: o
            for o in AddressOverride.objects.filter(raw_key__in={x.raw_key for x in licenses})
        }
        wanted = {}  # norm_key -> (normalized, street, city, state, zip) to look up
        waiting = {}  # norm_key -> [licenses]
        for lic in licenses:
            fix = overrides.get(lic.raw_key)
            if fix is not None and fix.action == AddressOverride.Action.IGNORE:
                fix = None  # only off the problems list: located as usual
            if fix is not None:
                self.counts["overrides"] += 1
                if fix.action == AddressOverride.Action.HIDE:
                    self._set(lic, None, Precision.HIDDEN, "override")
                    self.counts["hidden"] += 1
                    continue
                if fix.action == AddressOverride.Action.PIN:
                    self._set(lic, fix.location, Precision.PINNED, "override")
                    continue
                if fix.action == AddressOverride.Action.ZIP:
                    self._zip(lic, zips, "override")
                    continue
                # A correction: the spot found when it was saved (cached), never the bulk
                # geocoders; one single lookup if it isn't cached (say, imported).
                self._correct(lic, fix, zips)
                continue
            if not lic.street or lic.po_box_address or is_po_box(lic.street):
                # A PO box isn't where anyone is: the ZIP centre, no geocoder asked.
                self._zip(lic, zips, "po_box")
                self.counts["po_box"] += 1
                continue
            norm = normalized(lic.street, lic.city, lic.state, lic.zip_code)
            lic.norm_key = key(norm)
            wanted.setdefault(
                lic.norm_key,
                (norm, street_line(lic.street), lic.city, lic.state, zip5(lic.zip_code)),
            )
            waiting.setdefault(lic.norm_key, []).append(lic)

        cached = {g.norm_key: g for g in Geocode.objects.filter(norm_key__in=list(wanted))}
        ask = {}
        for nk, info in wanted.items():
            hit = cached.get(nk)
            if hit is not None and hit.location is not None:
                for lic in waiting[nk]:
                    self._set(lic, hit.location, Precision.ADDRESS, "cache")
                    self.counts["cache"] += 1
                continue
            if hit is not None and (hit.retry_after is None or hit.retry_after > self.now):
                for lic in waiting[nk]:  # a known miss, not due for another try yet
                    self._zip(lic, zips, "cache", due=hit.retry_after)
                    self.counts["cache"] += 1
                continue
            ask[nk] = info

        found = self._look_up(ask, cached)
        for nk in ask:
            if nk in found:
                lat, lon, provider, matched = found[nk]
                point = Point(lon, lat, srid=4326)
                Geocode.objects.update_or_create(
                    norm_key=nk,
                    defaults={
                        "normalized": ask[nk][0][:250],
                        "location": point,
                        "provider": provider,
                        "matched": matched,
                        "looked_up_at": self.now,
                        "retry_after": None,
                    },
                )
                for lic in waiting[nk]:
                    self._set(lic, point, Precision.ADDRESS, provider)
            elif nk in self.asked:
                old = cached.get(nk)
                Geocode.objects.update_or_create(
                    norm_key=nk,
                    defaults={
                        "normalized": ask[nk][0][:250],
                        "location": None,
                        "provider": "",
                        "matched": "",
                        "looked_up_at": self.now,
                        "retry_after": self.retry_after,
                        "tries": (old.tries + 1) if old else 1,
                    },
                )
                for lic in waiting[nk]:
                    self._zip(lic, zips, "not_found", due=self.retry_after)
            elif self.geocoders:
                # Not asked this run (a geocoder down, or Nominatim's share used up): still
                # due, so the next run tries; the ZIP centre meanwhile if it has no point.
                for lic in waiting[nk]:
                    if lic.location is None:
                        self._zip(lic, zips, "zip", due=lic.geocode_due)
            else:
                for lic in waiting[nk]:  # no geocoder set: ZIP centres only
                    self._zip(lic, zips, "zip")
        License.objects.bulk_update(licenses, FIELDS, batch_size=2000)

    def _look_up(self, ask, cached):
        """{norm_key: (lat, lon, provider, matched)}; self.asked: keys a geocoder answered
        (found or not), so a miss is only cached when it really was a miss."""
        found = {}
        self.asked = set()
        if not ask:
            return found
        keys = list(ask)
        if "tiger" in self.geocoders and not self.tiger_down:
            from . import tiger

            rows = [(str(i), *ask[nk][1:]) for i, nk in enumerate(keys)]
            try:
                matches, answered = tiger.geocode_batch(rows)
            except tiger.TigerError as exc:
                self.tiger_down = True
                self.counts["errors"] += 1
                self.errors.append(str(exc))
                logger.warning("ULS geocoding: %s", exc)
            else:
                self.counts["tiger_sent"] += len(answered)
                self.counts["tiger_found"] += len(matches)
                for i, nk in enumerate(keys):
                    if str(i) in matches:
                        lat, lon, matched = matches[str(i)]
                        found[nk] = (lat, lon, "tiger", matched)
                        self.asked.add(nk)
                    elif str(i) in answered and "census" not in self.geocoders:
                        self.asked.add(nk)  # TIGER only: its miss is the answer
            keys = [nk for nk in keys if nk not in found]  # Census gets the rest
        if "census" in self.geocoders and not self.census_down and keys:
            rows = []
            for i, nk in enumerate(keys):
                _norm, street, city, state, z = ask[nk]
                rows.append((str(i), street, city, state, z))
            try:
                matches = census_batch(rows)
            except GeocoderDown as exc:
                self.census_down = True
                self.counts["errors"] += 1
                self.errors.append(str(exc))
                logger.warning("ULS geocoding: %s", exc)
            else:
                self.counts["census_sent"] += len(rows)
                self.counts["census_found"] += len(matches)
                for i, nk in enumerate(keys):
                    self.asked.add(nk)
                    if str(i) in matches:
                        lat, lon, matched = matches[str(i)]
                        found[nk] = (lat, lon, "census", matched)
        if "nominatim" in self.geocoders:
            from apps.reports import geocode as single

            tried = set()
            for nk in keys:
                if nk in found or self.nominatim_left <= 0 or self.out_of_time():
                    continue
                if "census" in self.geocoders and nk not in self.asked:
                    continue  # Census is down: leave it for Census next run
                self.nominatim_left -= 1
                self.counts["nominatim_sent"] += 1
                try:
                    hit = single.nominatim(ask[nk][0])
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    self.counts["errors"] += 1
                    self.errors.append(f"Nominatim: {type(exc).__name__}")
                    self.nominatim_left = 0
                    if "census" not in self.geocoders:
                        self.asked.discard(nk)
                    continue
                self.asked.add(nk)
                tried.add(nk)
                if hit:
                    found[nk] = (hit[0], hit[1], "nominatim", "")
                    self.counts["nominatim_found"] += 1
            # A Census miss Nominatim hasn't had yet isn't a miss: it waits for Nominatim.
            self.asked = {nk for nk in self.asked if nk in found or nk in tried}
        return found


def _fixed():
    """Raw keys with a fix (not merely ignored): never geocoded, the fix is applied instead
    (owner request 2026-12-17)."""
    return AddressOverride.objects.exclude(action=AddressOverride.Action.IGNORE).values("raw_key")


def due(cfg, now):
    """Everything due in the chosen states, fixed or not."""
    query = License.objects.filter(geocode_due__lte=now)
    if not cfg["geocode_all"]:
        query = query.filter(state__in=cfg["states"])
    return query


def scope(cfg, now):
    """What the geocoders work through: due, and without a fix."""
    return due(cfg, now).exclude(raw_key__in=_fixed())


def fixes_due(cfg, now):
    """Due licenses whose address has a fix: the fix is applied, no geocoder asked."""
    return due(cfg, now).filter(raw_key__in=_fixed())


def run(budget_seconds=1200, cfg=None, now=None, raw_keys=None, progress=None, should_stop=None):
    """Geocode what's due, in chunks, for up to budget_seconds. Fixed addresses go first and
    only have their fix applied. progress(counts), if given, is called after each chunk.
    Returns (counts, errors)."""
    cfg = cfg or config.get()
    now = now or timezone.now()
    work = Pass(cfg, now, budget_seconds, should_stop)
    if not cfg["geocode_all"] and not cfg["states"] and raw_keys is None:
        return {**work.counts, "remaining": 0}, []
    if raw_keys is not None:
        queries = [License.objects.filter(raw_key__in=raw_keys)]
    else:
        queries = [fixes_due(cfg, now), scope(cfg, now)]
    for query in queries:
        last = 0
        while not work.out_of_time():
            licenses = list(query.filter(usi__gt=last).order_by("usi")[:CHUNK])
            if not licenses:
                break
            work.chunk(licenses)
            last = licenses[-1].usi
            if progress is not None:
                progress(dict(work.counts))
            if work.halted():
                break  # try again next run rather than fill the map with ZIP centres
        if work.halted():
            break
    remaining = scope(cfg, now).count() if raw_keys is None else 0
    out = {**work.counts, "remaining": remaining}
    if work.stopped:
        out["stopped"] = True
    return out, work.errors


def relocate(*raw_keys):
    """Geocode every license filed at these addresses now (after an administrator's fix)."""
    from . import boundaries

    License.objects.filter(raw_key__in=raw_keys).update(geocode_due=timezone.now())
    result = run(budget_seconds=60, raw_keys=list(raw_keys))
    boundaries.assign()
    return result
