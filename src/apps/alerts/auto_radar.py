"""Automatic radar site for the live map's single-site products (owner request 2026-12-24).

A person's Home radar (their profile) overrides everything. Otherwise the radar nearest the
first of these that exists:

1. where they are: their device's live position (live tracking on), or their APRS
   position, if it's newer than the window set in Config → Map → Automatic radar;
2. their Home place (else their ZIP code's centre);
3. the middle of their primary CWA;
4. the middle of the site's primary CWA.

candidates() gives every step's radar in that order, without repeats, so a radar with
nothing current can be passed over for the next (apps.core.views.map_radar). With none of
these (e.g. signed out and no CWA selected yet), the map falls back to the radar nearest
the middle of the map.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from apps.core.models import SiteSetting

from . import radar

KEY = "map.auto_radar"
DEFAULTS = {"position_hours": 3}
POSITION_HOURS_CHOICES = [2, 3, 4]


@dataclass(frozen=True)
class Candidate:
    site: str
    why: str  # shown on the map, e.g. "nearest your APRS position"
    home: bool = False  # the person's Home radar: no fallback past it


def get():
    row = SiteSetting.read(KEY)
    value = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        value.update({k: v for k, v in row.value.items() if k in DEFAULTS})
    if value["position_hours"] not in POSITION_HOURS_CHOICES:
        value["position_hours"] = DEFAULTS["position_hours"]
    return value


def save(by=None, **changes):
    value = get()
    value.update({k: v for k, v in changes.items() if k in DEFAULTS})
    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})
    return get()


def _current_position(user, now, hours):
    from apps.accounts.models import UserPresence

    presence = UserPresence.objects.filter(user=user).first()
    if presence is None or presence.location is None or presence.located_at is None:
        return None, ""
    if presence.located_at < now - timedelta(hours=hours):
        return None, ""
    if presence.source == "aprs":
        return presence.location, "your APRS position"
    if presence.tracking:
        return presence.location, "your location"
    return None, ""


def _home(user):
    from apps.accounts.models import SavedPlace

    place = SavedPlace.objects.filter(user=user, kind="home").first()
    if place is not None:
        return place.location, "your Home place"
    if user.zip_location is not None:
        return user.zip_location, "your ZIP code"
    return None, ""


def _middle(office):
    if office is None or office.boundary is None:
        return None
    return office.boundary.point_on_surface


def _user_cwa(user):
    from apps.accounts.models import UserOffice

    row = UserOffice.objects.filter(user=user, is_primary=True).select_related("office").first()
    office = row.office if row else None
    return _middle(office), f"the middle of your primary CWA ({office.code})" if office else ""


def _site_cwa():
    from .models import Office

    office = Office.objects.filter(is_selected=True).order_by("-is_primary", "code").first()
    return _middle(office), f"the middle of this site's CWA ({office.code})" if office else ""


def candidates(user, now=None):
    """The radars to try, best first: [Candidate]. Empty when there's nothing to go on."""
    now = now or timezone.now()
    signed_in = getattr(user, "is_authenticated", False)
    if signed_in and user.home_radar:
        site = radar.valid_site(user.home_radar)
        if site:
            return [Candidate(site, "your Home radar", home=True)]
    steps = []
    if signed_in:
        steps.append(lambda: _current_position(user, now, get()["position_hours"]))
        steps.append(lambda: _home(user))
        steps.append(lambda: _user_cwa(user))
    steps.append(_site_cwa)
    found, seen = [], set()
    for step in steps:
        point, why = step()
        if point is None:
            continue
        site = radar.nearest_site(point)
        if site and site["id"] not in seen:
            seen.add(site["id"])
            found.append(Candidate(site["id"], "nearest " + why))
    return found


def site_choices():
    """(id, label) for the profile's Home radar list, e.g. ("BMX", "KBMX · Birmingham").
    From the shipped NEXRAD list, so the profile page never waits on IEM."""
    sites = sorted(radar._builtin_sites(), key=lambda s: radar.icao(s["id"]))
    return [(s["id"], f"{radar.icao(s['id'])} · {s['name']}") for s in sites]
