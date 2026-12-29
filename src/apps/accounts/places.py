"""A person's Home and Work on their own map (owner request 2026-12-04; start of FR-90/91).

Private by design: only the person sees them, on their own map (the page carries them
inline for the signed-in viewer; they're never in the shared map data, exports, reports or
Slack). Addresses they look up aren't added to the shared place cache.
"""

from django.contrib.gis.geos import Point
from django.db import transaction

from .models import SavedPlace

KINDS = [(k, label) for k, label in SavedPlace.Kind.choices]
ICONS = {"home": "🏠", "work": "💼"}


class PlaceError(ValueError):
    pass


def for_user(user):
    if not getattr(user, "is_authenticated", False):
        return {}
    # Loops over many people prefetch them (prefetch_related("saved_places")): use those
    # rather than a query per person.
    prefetched = getattr(user, "_prefetched_objects_cache", {}).get("saved_places")
    rows = prefetched if prefetched is not None else SavedPlace.objects.filter(user=user)
    return {p.kind: p for p in rows}


def geojson(user):
    """The person's places as a FeatureCollection for their own map."""
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [p.location.x, p.location.y]},
            "properties": {
                "kind": p.kind,
                "label": p.name or p.get_kind_display(),
                "icon": ICONS.get(p.kind, "📍"),
                "address": p.address,
            },
        }
        for p in for_user(user).values()
    ]
    return {"type": "FeatureCollection", "features": features}


def point(lat, lon):
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError) as exc:
        raise PlaceError("Place it on the map or look up the address first.") from exc
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise PlaceError("That point isn't on the map.")
    return Point(round(lon, 6), round(lat, 6), srid=4326)


def save(user, kind, lat=None, lon=None, address="", clear=False):
    """Set or clear one place. Returns the SavedPlace, or None when cleared."""
    if kind not in dict(KINDS):
        raise PlaceError("Unknown place.")
    with transaction.atomic():
        if clear:
            SavedPlace.objects.filter(user=user, kind=kind).delete()
            return None
        place, _ = SavedPlace.objects.update_or_create(
            user=user,
            kind=kind,
            defaults={"location": point(lat, lon), "address": (address or "").strip()[:200]},
        )
    return place


def lookup(address):
    """(lat, lon) for an address, with the site's geocoders; nothing is cached."""
    from apps.reports import geocode

    address = (address or "").strip()[:200]
    if len(address) < 4:
        raise PlaceError("Type an address, or a city and state.")
    found = geocode.lookup([address], remember=False)
    if not found:
        raise PlaceError(
            "Couldn't find that address. Try adding the city and state, or tap the map."
        )
    return found[0], found[1]


class LookupLimited(PlaceError):
    pass


def lookup_for_user(user, address):
    """Share one lookup allowance between Find and saving a typed address."""
    from django.core.cache import cache

    from apps.core import limits
    from apps.reports import config

    key = f"places-lookup:{user.pk}"
    count = cache.get(key, 0)
    if count >= config.get()["lookups_per_minute"]:
        limits.site_hit("places_lookup", user)
        raise LookupLimited("Too many lookups. Try again in a minute.")
    cache.set(key, count + 1, 60)
    return lookup(address)
