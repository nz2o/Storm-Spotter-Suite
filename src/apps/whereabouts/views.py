"""The People positions map layer and GR placefile (owner request 2026-12-18)."""

import math

from django.conf import settings
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.gzip import gzip_page
from django.views.decorators.http import require_GET

from . import config, resolve

MAX_SPAN = 3.0  # degrees: wider, FCC addresses are left out (too many), except for Everyone
UNLIMITED = (-180.0, -90.0, 180.0, 90.0)


def map_config(user=None):
    cfg = config.get()
    if not config.visible_to(user, cfg):
        return {}
    return {
        "peopleUrl": reverse("map-people"),
        "peopleShows": list(resolve.SHOWS.items()),
        "peopleSources": resolve.SOURCES,
        "peopleWindow": cfg["window"],
        "peopleRecent": resolve.RECENT_MINUTES,
    }


def _bbox(text):
    try:
        west, south, east, north = (float(x) for x in text.split(","))
    except ValueError:
        return None
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        return None
    return west, south, east, north


def _person_url(person):
    return reverse("person", args=[person.user_id]) if person.user_id else ""


def feature(person, source, at, lat, lon):
    return {
        "lat": round(lat, 5), "lon": round(lon, 5), "name": person.name,
        "amateur": person.amateur, "gmrs": person.gmrs, "source": source,
        "at": at.isoformat() if at else None, "member": bool(person.user_id),
        "url": _person_url(person),
    }  # fmt: skip


def _show(request):
    show = request.GET.get("show", "everyone")
    return show if show in resolve.SHOWS else "everyone"


@require_GET
@gzip_page
def map_people(request):
    if not config.visible_to(request.user):
        return JsonResponse({"off": True}, status=404)
    box = _bbox(request.GET.get("bbox", ""))
    if box is None:
        return JsonResponse({"error": "bbox=west,south,east,north"}, status=400)
    west, south, east, north = box
    show = _show(request)
    placed, covered = resolve.placed(show)
    people = [
        feature(*row) for row in placed
        if west <= row[4] <= east and south <= row[3] <= north
    ]  # fmt: skip
    note, more = "", False
    if show not in ("spotters", "recent"):
        # Everyone: at any zoom (owner request 2026-12-18), up to Config's limit.
        limit = config.get()["map_max"] or None
        if show != "everyone" and (east - west > MAX_SPAN or north - south > MAX_SPAN):
            note = "Zoom in to add those placed at their FCC license address"
        else:
            rows, more = resolve.fcc_fallback(show, box, covered, limit, resolve.member_calls())
            people += [feature(*row) for row in rows]
            if more:
                note = f"Showing the first {limit:,} FCC addresses here: zoom in for the rest"
    response = JsonResponse({"people": people, "note": note, "truncated": more})
    response["Cache-Control"] = "no-store"
    return response


# --- the GR placefile -----------------------------------------------------------------------

COLORS = {
    "aprs": "#60a5fa", "sn": "#c084fc", "app": "#4ade80", "home": "#e5e7eb", "zip": "#9ca3af",
    "uls": "#f59e0b", "ulszip": "#b45309", "place": "#86efac",
}  # fmt: skip
ICON_ORDER = list(COLORS)


def _miles_box(lat, lon, miles):
    dlat = miles / 69.0
    dlon = miles / max(1.0, 69.0 * math.cos(math.radians(lat)))
    return lon - dlon, lat - dlat, lon + dlon, lat + dlat


def feed_lines(user, show, lat=None, lon=None, zone=None):
    """The placefile's lines after its header: everyone placed by the rules (current ones
    anywhere in the area; Home and FCC addresses only near GR's spot, when Config allows),
    an icon coloured by where the position came from, labelled with the callsign or name
    while zoomed in."""
    from django.contrib.gis.geos import Point

    from apps.placefiles.feeds import _hover, _labelled, _when

    cfg = config.get()
    placed, covered = resolve.placed(show)
    near = None
    if show == "everyone" or not cfg["feed_radius"]:
        near = UNLIMITED  # Everyone: unlimited draw distance (owner request 2026-12-18)
    elif lat is not None and lon is not None:
        near = _miles_box(lat, lon, cfg["feed_radius"])
    rows = []
    for row in placed:
        source = row[1]
        if source in resolve.CURRENT:
            rows.append(row)
        elif (
            cfg["feed_fallbacks"]
            and near
            and near[0] <= row[4] <= near[2]
            and (near[1] <= row[3] <= near[3])
        ):
            rows.append(row)
    cap = cfg["feed_max"] or None  # 0: no limit
    if cfg["feed_fallbacks"] and near and show not in ("spotters", "recent"):
        room = None if cap is None else max(0, cap - len(rows))
        extra, _ = resolve.fcc_fallback(show, near, covered, room, resolve.member_calls())
        rows += extra
    if cap is not None:
        rows = rows[:cap]
    lines = []
    for person, source, at, plat, plon in rows:
        hover = _hover(
            " · ".join(x for x in (person.name, person.amateur, person.gmrs) if x),
            resolve.SOURCES[source] + (f", {_when(at, zone)}" if at and zone else ""),
            "Guesswork: where they probably are.",
        )
        label = person.amateur or person.gmrs or person.name
        lines += _labelled(Point(plon, plat, srid=4326), ICON_ORDER.index(source) + 1, hover,
                           label=label)  # fmt: skip
    return lines


def admin_url():
    return f"{settings.ADMIN_BASE_URL}/config/people/" if settings.ADMIN_BASE_URL else ""
