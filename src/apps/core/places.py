"""Remembered places (core_place): typed place -> point, so a place is geocoded once."""

from django.contrib.gis.geos import Point
from django.db.models import F

from .models import Place, normalize_place


def find(text):
    """(lat, lon) for a place already in the table, or None."""
    key = normalize_place(text)
    if not key:
        return None
    place = Place.objects.filter(key=key).first()
    if place is None:
        return None
    Place.objects.filter(pk=place.pk).update(uses=F("uses") + 1)
    return place.location.y, place.location.x


def remember(text, lat, lon, source=Place.Source.GEOCODER, provider=""):
    """Store where a typed place is. A pin always wins; a geocoder never overwrites a pin."""
    key = normalize_place(text)
    if not key:
        return None
    point = Point(lon, lat, srid=4326)
    place = Place.objects.filter(key=key).first()
    if place is None:
        return Place.objects.create(
            key=key, text=text.strip()[:200], location=point, source=source, provider=provider
        )
    if source == Place.Source.PINNED or place.source != Place.Source.PINNED:
        place.location, place.source, place.provider = point, source, provider
        place.save(update_fields=["location", "source", "provider", "updated_at"])
    return place
