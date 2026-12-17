"""A net's key points (FR-17; owner request 2026-12-16): ICS posts, staging areas and other
sites, as a point or an area, for net control to set from an address or on the net map, move
(reset) or remove. Each change is a net log line (with the spot, so the log's 📍 shows it on
the map). Net-scoped: shown on that net's map only."""

import json

from django.contrib.gis.geos import GEOSException, GEOSGeometry
from django.db import transaction
from django.utils import timezone

from .models import KEY_POINT_KINDS, KEY_POINT_LABELS, KeyPoint, LogEntry
from .service import NetError, _locked, _log, _point, _require_active

MAX_CORNERS = 200


def active(net):
    return net.key_points.filter(removed_at__isnull=True)


def _area(data):
    """A polygon from the net map's drawing: GeoJSON {"type": "Polygon", "coordinates"}."""
    try:
        if isinstance(data, str):
            data = json.loads(data)
        if data.get("type") != "Polygon":
            raise ValueError
        ring = [(float(x), float(y)) for x, y in data["coordinates"][0]]
    except (TypeError, ValueError, KeyError, IndexError):
        raise NetError("The area didn't come through; draw it again.") from None
    if ring and ring[0] != ring[-1]:
        ring.append(ring[0])
    if len(set(ring)) < 3:
        raise NetError("An area needs at least three corners.")
    if len(ring) > MAX_CORNERS + 1:
        raise NetError(f"An area can have at most {MAX_CORNERS} corners.")
    if not all(-180 <= x <= 180 and -90 <= y <= 90 for x, y in ring):
        raise NetError("The area is off the map; draw it again.")
    try:
        geom = GEOSGeometry("POLYGON((" + ", ".join(f"{x} {y}" for x, y in ring) + "))", srid=4326)
    except (GEOSException, ValueError):
        raise NetError("The area didn't come through; draw it again.") from None
    if not geom.valid:
        raise NetError("The area's edges cross each other; draw it again, corner by corner.")
    return geom


def _lookup(address):
    from apps.accounts import places

    try:
        lat, lon = places.lookup(address)
    except places.PlaceError as exc:
        raise NetError(str(exc)) from None
    return _point(lat, lon)


def _where_text(point, address):
    if address:
        return address
    return f"{point.y:.5f}, {point.x:.5f}"


def save(net, by, kind, name="", notes="", address="", lat=None, lon=None, area=None,
         point_id=None):  # fmt: skip
    """Set a new key point, or move / change one (point_id). Where it is comes from, in
    order: an area drawn on the map, a spot pinned on it, or an address looked up; moving
    an existing one may also keep its place and change only the name, type or notes."""
    if kind not in KEY_POINT_LABELS:
        raise NetError("Choose what kind of place it is.")
    name = " ".join((name or "").split())[:80] or KEY_POINT_LABELS[kind]
    notes = " ".join((notes or "").split())[:500]
    address = " ".join((address or "").split())[:200]
    geom = _area(area) if area else _point(lat, lon)
    if geom is None and address:
        geom = _lookup(address)
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        point = None
        if point_id:
            point = active(net).filter(pk=point_id).first()
            if point is None:
                raise NetError("That key point isn't there any more.")
        if point is None and geom is None:
            raise NetError("Put it on the map: an address, a pin or an area.")
        now = timezone.now()
        moved = geom is not None and point is not None
        if point is None:
            point = KeyPoint(net=net, kind=kind, name=name, notes=notes, geom=geom,
                             address=address, set_at=now, set_by=by)  # fmt: skip
            verb = "set"
        else:
            point.kind, point.name, point.notes = kind, name, notes
            if moved:
                point.geom, point.address, point.set_at, point.set_by = geom, address, now, by
            verb = "moved" if moved else "changed"
        point.save()
        where = point.geom.point_on_surface if point.is_area else point.geom
        shape = "area" if point.is_area else ""
        # Where it is goes in the entry's location (the log's 📍 shows it on the map).
        text = f"{point.kind_label} “{point.name}” {verb}" + (" (an area)" if shape else "")
        if notes:
            text += f": {notes}"
        entry = _log(net, LogEntry.Kind.KEY_POINT, text[:2000], by=by)
        entry.location = where
        entry.location_text = (point.address or _where_text(where, ""))[:200]
        entry.save(update_fields=["location", "location_text"])
    return point


def remove(net, by, point_id):
    with transaction.atomic():
        net = _locked(net)
        _require_active(net)
        point = active(net).filter(pk=point_id).first()
        if point is None:
            raise NetError("That key point isn't there any more.")
        point.removed_at = timezone.now()
        point.save(update_fields=["removed_at"])
        _log(net, LogEntry.Kind.KEY_POINT, f"{point.kind_label} “{point.name}” removed", by=by)
    return point


def features(net):
    colours = {k: (badge, colour) for k, _, badge, colour in KEY_POINT_KINDS}
    out = []
    for p in active(net):
        badge, colour = colours.get(p.kind, ("★", "#e5e7eb"))
        out.append({
            "type": "Feature",
            "geometry": json.loads(p.geom.geojson),
            "properties": {
                "id": p.pk, "kind": p.kind, "kindLabel": p.kind_label, "name": p.name,
                "notes": p.notes, "address": p.address, "badge": badge, "color": colour,
                "set": p.set_at.isoformat().replace("+00:00", "Z"),
            },
        })  # fmt: skip
    return {"type": "FeatureCollection", "features": out}
