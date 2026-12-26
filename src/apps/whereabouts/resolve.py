"""Where people probably are (owner request 2026-12-18): one best-known position per person,
some of it guesswork.

Who:
- members (approved, active accounts), with their amateur and GMRS callsigns;
- APRS stations heard recently (a person's own stations: moving, fixed or other; not
  objects, weather stations, digipeaters or iGates), by callsign without the SSID;
- Spotter Network spotters (apps.whereabouts.spotternet), matched to a member by callsign,
  then email, then phone, then name (only when exactly one member has it);
- every FCC licensee, at their license address, as the last resort (added by the map and
  placefile near where they look: there are over a million); those whose address isn't
  located (states not geocoded, not reached yet, or not found) at their ZIP code centre.

Which position, by what's shown:
- "everyone" (owner request 2026-12-18): the newest of Spotter Network, APRS and the app
  within the window, whoever they are; else Home; else the FCC address for their callsign.
- "recent": everyone with any of those in the last 24 hours, at the newest; nobody else.
A member whose app status is Home or Work (their saved place, shared on arriving there)
counts as there as of when the app last saw them (owner request 2026-12-18).
- "licensed" (amateur and GMRS) and "amateur": the newest of APRS, Spotter Network and the
  app (live tracking) within the window; else Home; else the FCC license address.
- "gmrs" and "spotters" (no license): the same without APRS.
Home is the member's saved Home place (else their ZIP code centre), only if they opted in
(Places → Home & Work).
"""

import re
from dataclasses import dataclass, field
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from . import config, spotternet

SHOWS = {
    "everyone": "Everyone",
    "recent": "Everyone heard from in the last 24 hours",
    "licensed": "Licensed (amateur and GMRS)",
    "amateur": "Amateur radio",
    "gmrs": "GMRS",
    "spotters": "Storm spotters with no license",
}
SOURCES = {
    "aprs": "APRS",
    "sn": "Spotter Network",
    "app": "The app (live tracking)",
    "place": "The app: at their Home or Work (as of when the app last saw them)",
    "home": "Home (their saved place)",
    "zip": "Home (their ZIP code centre)",
    "uls": "FCC license address",
    "ulszip": "FCC license ZIP code centre (address not located)",
}
CURRENT = ("aprs", "sn", "app", "place")
RECENT_MINUTES = 24 * 60  # the "recent" show's window
APRS_KINDS = "moving,fixed,other"
CACHE_SECONDS = 60
GMRS_FORM = re.compile(r"[A-Z]{4}\d{3}|[A-Z]{3}\d{4}")


@dataclass
class Person:
    key: str
    name: str = ""
    amateur: str = ""  # callsigns
    gmrs: str = ""
    user_id: int | None = None
    positions: list = field(default_factory=list)  # (at, source, lat, lon)

    @property
    def calls(self):
        return [c for c in (self.amateur, self.gmrs) if c]


def base_call(call):
    return (call or "").upper().split("-", 1)[0].strip()


def _aprs(since_minutes):
    """[(base call, at, lat, lon)] heard in the window, newest first; [] if APRS is off or
    unavailable."""
    from apps.aprs import client
    from apps.aprs.live import AMBIGUITY_M

    if not client.configured():
        return []
    try:
        data = client.get("/v1/stations", {"since": since_minutes, "kinds": APRS_KINDS}) or {}
    except client.MonitorUnavailable:
        return []
    out = []
    for s in data.get("stations", []):
        if s.get("ambiguity", 0) not in AMBIGUITY_M:
            continue  # made vague on purpose
        when = _parse(s.get("last_heard"))
        if when is not None:
            out.append((base_call(s.get("callsign")), when, s["lat"], s["lon"]))
    return out


def _parse(text):
    from datetime import datetime

    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _license_services(calls):
    """{callsign: "amateur" / "gmrs"} for those the FCC data holds."""
    from apps.uls.models import License

    if not calls:
        return {}
    return dict(License.objects.filter(callsign__in=list(calls)).values_list("callsign", "service"))


def _members():
    from apps.accounts.models import User

    return list(
        User.objects.filter(is_active=True, approval_status=User.Approval.APPROVED)
        .select_related("presence")
        # Saved places: for those at Home or Work (_app_position), one query, not one each.
        .prefetch_related("phones", "saved_places")
    )


def _app_position(user, presence):
    """(at, source, lat, lon) from the app, or None. A Home or Work status at the saved place
    is current as of when the app last saw them; otherwise the last recorded position."""
    from apps.accounts.presence import STATIC, static_place

    if presence is None or not presence.location or not presence.located_at:
        return None
    lat, lon = presence.location.y, presence.location.x
    if presence.status in STATIC and presence.source != "aprs":
        place = static_place(user, presence.status)
        if place is not None and presence.location.equals_exact(place, 1e-6):
            at = max(presence.located_at, user.last_seen_at or presence.located_at)
            return at, "place", lat, lon
    return presence.located_at, "aprs" if presence.source == "aprs" else "app", lat, lon


def _name_key(name):
    return " ".join((name or "").lower().split())


def gather(now=None, window=None):
    """Everyone with a known position of any kind except the FCC address: {key: Person}.
    window: minutes a position stays current (Config's, unless given). Cached for a minute
    (the whole area, every show)."""
    now = now or timezone.now()
    cfg = dict(config.get())
    if window:
        cfg["window"] = window
    key = f"whereabouts:gather:{cfg['window']}:{cfg.get('sn_placefile')}"
    found = cache.get(key)
    if found is not None:
        return found
    since = now - timedelta(minutes=cfg["window"])
    people, by_call, by_email, by_phone, by_name = {}, {}, {}, {}, {}
    members = _members()
    homes = {
        u.pk: p.location
        for u in members if u.home_in_positions
        for p in u.saved_places.all() if p.kind == "home"
    }  # fmt: skip
    for u in members:
        p = Person(
            key=f"u{u.pk}", name=u.get_full_name() or u.username,
            amateur=(u.callsign or "").upper(), gmrs=(u.gmrs_callsign or "").upper(),
            user_id=u.pk,
        )  # fmt: skip
        people[p.key] = p
        for call in p.calls:
            by_call[call] = p
        if u.email:
            by_email.setdefault(u.email.lower(), p)
        for phone in u.phones.all():
            if spotternet.digits(phone.number):
                by_phone.setdefault(spotternet.digits(phone.number), p)
        name = _name_key(u.get_full_name())
        if name:
            by_name.setdefault(name, []).append(p)
        app = _app_position(u, getattr(u, "presence", None))
        if app is not None and app[0] >= since:
            p.positions.append(app)
        if u.home_in_positions:
            if u.pk in homes:
                p.positions.append((None, "home", homes[u.pk].y, homes[u.pk].x))
            elif u.zip_location:
                p.positions.append((None, "zip", u.zip_location.y, u.zip_location.x))

    def standalone(call, name=""):
        p = people.get(f"c{call}")
        if p is None:
            p = people[f"c{call}"] = Person(key=f"c{call}", name=name)
            by_call[call] = p
            unknown.add(call)
        return p

    unknown = set()
    for call, at, lat, lon in _aprs(cfg["window"]):
        p = by_call.get(call) or standalone(call)
        if p.user_id is None and not p.amateur and not p.gmrs:
            p.amateur = call  # heard on APRS: an amateur station
        p.positions.append((at, "aprs", lat, lon))
    for s in spotternet.spotters(cfg, since):
        call = s["callsign"]
        p = by_call.get(call) if call else None
        if p is None and s["email"]:
            p = by_email.get(s["email"])
        if p is None and s["phone"]:
            p = by_phone.get(s["phone"])
        if p is None and s["name"]:
            same = by_name.get(_name_key(s["name"]), [])
            p = same[0] if len(same) == 1 else None
        if p is None and call:
            p = standalone(call, s["name"])
        if p is None:
            name = _name_key(s["name"])
            p = people.setdefault(f"s{name}", Person(key=f"s{name}", name=s["name"]))
        if call and p.user_id is None and call not in (p.amateur, p.gmrs):
            unknown.add(call)
            p.amateur = p.amateur or call  # sorted out below
        if s["name"] and not p.name:
            p.name = s["name"]
        p.positions.append((s["at"], "sn", s["lat"], s["lon"]))
    # Not members: which service their callsign is (the FCC data), else by its form.
    services = _license_services(unknown)
    for p in people.values():
        if p.user_id is None and p.amateur and services.get(p.amateur) == "gmrs":
            p.gmrs, p.amateur = p.amateur, ""
        elif p.user_id is None and p.amateur and p.amateur not in services:
            if GMRS_FORM.fullmatch(p.amateur) and not any(x[1] == "aprs" for x in p.positions):
                p.gmrs, p.amateur = p.amateur, ""  # 4 letters and 3 digits: GMRS's form
    cache.set(key, people, CACHE_SECONDS)
    return people


def in_show(person, show):
    if show in ("everyone", "recent"):
        return True
    if show == "amateur":
        return bool(person.amateur)
    if show == "gmrs":
        return bool(person.gmrs)
    if show == "spotters":
        return not person.calls
    return bool(person.calls)


def best(person, show):
    """(source, at, lat, lon) by the rules for this show, or None (then the FCC address,
    if any, is used by the caller)."""
    everyone = ("everyone", "recent", "licensed", "amateur")
    allowed = CURRENT if show in everyone else ("sn", "app", "place")
    current = [x for x in person.positions if x[1] in allowed and x[0] is not None]
    if current:
        at, source, lat, lon = max(current, key=lambda x: x[0])
        return source, at, lat, lon
    if show == "recent":
        return None  # only those heard from
    for wanted in ("home", "zip"):
        for _at, source, lat, lon in person.positions:
            if source == wanted:
                return source, None, lat, lon
    return None


def services_for(show):
    return {"amateur": ["amateur"], "gmrs": ["gmrs"], "spotters": []}.get(show, ["amateur", "gmrs"])


def placed(show, now=None):
    """[(person, source, at, lat, lon)] for those in this show with a position by the rules
    (not counting FCC addresses), and the callsigns they cover (left out of the FCC
    fallback, which the caller adds)."""
    out, covered = [], set()
    window = RECENT_MINUTES if show == "recent" else None
    for person in gather(now, window).values():
        if not in_show(person, show):
            continue
        found = best(person, show)
        if found is None:
            continue
        out.append((person, *found))
        covered.update(person.calls)
    return out, covered


def _coord(function):
    from django.db.models import F, FloatField, Func

    return Func(F("location"), function=function, output_field=FloatField())


def fcc_fallback(show, box, covered, limit, members=None):
    """Licensees in the box (west, south, east, north) at their FCC address, for those not
    placed otherwise: [(person, "uls", None, lat, lon)], and whether there were more
    (limit None: no limit). Licenses with no location (their state isn't geocoded, or not
    yet, or the address wasn't found) come at their ZIP code centre ("ulszip") when that
    centre is in the box. Those an administrator left off the map stay off. A household's
    two licenses (amateur and GMRS, same name and address) show once."""
    from django.contrib.gis.geos import Polygon
    from django.db.models.functions import Substr

    from apps.core.models import ZipCentroid
    from apps.uls import config as uls_config
    from apps.uls.models import License, Precision

    services = [s for s in services_for(show) if s in uls_config.services()]
    if not services or show == "recent":
        return [], False
    area = Polygon.from_bbox(box)
    fields = ("callsign", "service", "name", "raw_key")
    want = None if limit is None else limit + len(covered) + 1
    # Coordinates as plain numbers: up to Config's limit (100,000 by default) of these, and
    # making a geometry object of each just to read it back was most of the time.
    query = License.objects.filter(
        location__within=area, service__in=services,
        precision__in=[Precision.ADDRESS, Precision.PINNED, Precision.ZIP],
    ).values_list(*fields, _coord("ST_Y"), _coord("ST_X"))  # fmt: skip
    rows = [(*r[:4], "uls", r[4], r[5]) for r in (query if want is None else query[:want])]
    if want is None or len(rows) < want:
        centres = {
            z: (pt.y, pt.x)
            for z, pt in ZipCentroid.objects.filter(location__within=area).values_list(
                "zip_code", "location"
            )
        }
        if centres:
            unlocated = (
                License.objects.annotate(zip5=Substr("zip_code", 1, 5))
                .filter(location__isnull=True, zip5__in=list(centres), service__in=services)
                .exclude(precision=Precision.HIDDEN)
                .values_list(*fields, "zip5")
            )
            if want is not None:
                unlocated = unlocated[: want - len(rows)]
            rows += [(*r[:4], "ulszip", *centres[r[4]]) for r in unlocated]
    members = members if members is not None else {}
    out, seen = [], set()
    for callsign, service, name, raw_key, source, lat, lon in rows:
        if callsign in covered:
            continue
        twin = (raw_key, (name or "").upper())
        if twin in seen:
            continue
        seen.add(twin)
        p = members.get(callsign) or Person(key=f"c{callsign}", name=name or "")
        if not p.calls:
            setattr(p, service, callsign)
        out.append((p, source, None, lat, lon))
        if limit is not None and len(out) > limit:
            break
    if limit is None:
        return out, False
    return out[:limit], len(out) > limit


def member_calls():
    """{callsign: Person} for members (so an FCC address shows their name and link)."""
    return {c: p for p in gather().values() if p.user_id for c in p.calls}
