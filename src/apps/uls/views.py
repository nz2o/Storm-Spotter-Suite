"""The Radio operators map layer (FR-10): amateur (and, if kept, GMRS) licensees' FCC mailing
addresses, for the area in view. Public FCC data; who sees the layer is Config's choice
(default: signed-in users)."""

import math

from django.conf import settings
from django.contrib.gis.geos import Polygon
from django.http import JsonResponse
from django.views.decorators.gzip import gzip_page
from django.views.decorators.http import require_GET

from apps.accounts.suspension import is_admin

from . import config
from .models import License, Precision

CLASSES = {
    "E": "Amateur Extra",
    "A": "Advanced",
    "G": "General",
    "T": "Technician",
    "N": "Novice",
    "P": "Technician Plus",
}
# Wider than this, or with more operators than MAX_ROWS in view, they're grouped into count
# bubbles on a grid of about GRID cells across the view (owner request 2026-12-17: any zoom,
# with the national data set).
MAX_SPAN = 3.0  # degrees
MAX_ROWS = 3000
# An administrator's "Show as" (owner request 2026-12-18): counties, ZIP codes or single
# operators at any zoom. Single operators then come up to this many (drawn on a canvas).
ADMIN_MAX_ROWS = 25000
VIEWS = ("county", "zip", "points")
GRID = 32
CLUSTER_CACHE = 600
CLUSTER_SQL = """
SELECT count(*), avg(ST_Y(location)), avg(ST_X(location)),
       bool_and(service = 'gmrs'), bool_and(precision = 'zip')
FROM uls_license
WHERE location && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)
  AND precision = ANY(%(shown)s) AND service = ANY(%(services)s)
GROUP BY floor(ST_X(location) / %(g)s), floor(ST_Y(location) / %(g)s)
"""


def visible_to(user, cfg=None):
    cfg = cfg or config.get()
    if not cfg["enabled"]:
        return False
    if cfg["audience"] == "everyone":
        return True
    if cfg["audience"] == "admins":
        return is_admin(user)
    return bool(user is not None and user.is_authenticated)


def map_config(user=None):
    """What the home and net maps need for the layer; nothing while it's off or hidden."""
    cfg = config.get()
    if not visible_to(user, cfg):
        return {}
    from django.urls import reverse

    kept = config.services(cfg)
    return {
        "ulsUrl": reverse("map-operators"),
        "ulsDefaultOn": cfg["layer_default_on"],
        "ulsMinZoom": cfg["min_zoom"],
        "ulsMarkerZoom": cfg["marker_zoom"] if cfg["grouping"] == "areas" else 0,
        "ulsServices": [[s, config.SERVICE_LABELS[s]] for s in kept],
        "ulsAdmin": is_admin(user),
        "ulsLabel": "Amateur operators (FCC)"
        if kept == ["amateur"]
        else "GMRS licensees (FCC)"
        if kept == ["gmrs"]
        else "Radio operators (FCC: amateur, GMRS)",
    }


def check_config():
    """Map pop-ups' callsign marks (apps.uls.verify), once some FCC data is loaded."""
    from django.urls import reverse

    from .verify import loaded_services

    return {"csCheckUrl": reverse("map-callsign-checks")} if loaded_services() else {}


def _bbox(text):
    try:
        west, south, east, north = (float(x) for x in text.split(","))
    except ValueError:
        return None
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        return None
    return west, south, east, north


def operator_json(lic):
    return {
        "call": lic.callsign,
        "service": lic.service,
        "name": lic.name,
        "class": "GMRS" if lic.service == "gmrs" else CLASSES.get(lic.operator_class, ""),
        "club": lic.applicant_type == "B",
        "trustee": lic.trustee_callsign,
        "city": lic.city.title() if lic.city.isupper() else lic.city,
        "address": lic.address_text,
        "po_box": lic.po_box_address,
        "maps": lic.maps_url,
        "maps_label": lic.maps_link[1],
        "state": lic.state,
        "expires": lic.expires.isoformat() if lic.expires else "",
        "usi": lic.usi,
    }


@gzip_page  # shaded areas are shapes, which compress several times over
@require_GET
def map_operators(request):
    """Operators in the box, grouped by spot (one marker for a household or club)."""
    cfg = config.get()
    if not visible_to(request.user, cfg):
        return JsonResponse({"off": True}, status=404)
    box = _bbox(request.GET.get("bbox", ""))
    if box is None:
        return JsonResponse({"error": "bbox=west,south,east,north"}, status=400)
    west, south, east, north = box
    shown = [Precision.ADDRESS, Precision.PINNED]
    if cfg["show_approximate"]:
        shown.append(Precision.ZIP)
    services = config.services(cfg)
    asked = [x for x in request.GET.get("svc", "").split(",") if x]
    if asked:  # the Amateur / GMRS filters
        services = [x for x in services if x in asked]
    # Below Config's zoom the map doesn't ask at all. Zoomed out or busy, operators come
    # grouped as Config says: shaded counties / ZIP codes, count bubbles, or not at all (then
    # the first MAX_ROWS, and "truncated").
    wide = east - west > MAX_SPAN or north - south > MAX_SPAN
    query = License.objects.filter(
        location__within=Polygon.from_bbox(box), precision__in=shown, service__in=services
    )
    mode = cfg["grouping"]
    try:
        zoom = int(request.GET.get("z", "0"))
    except ValueError:
        zoom = 0
    from . import boundaries

    # An administrator's "Show as": counties, ZIP codes or single operators, whatever the zoom.
    view = request.GET.get("view", "")
    if view not in VIEWS or not is_admin(request.user):
        view = ""
    if view in ("county", "zip"):
        if not boundaries.loaded()[view]:
            return _no_store({"groups": [], "noAreas": True})
        coarse = zoom < 7 if view == "county" else zoom < 10
        areas, top = boundaries.shapes(view, box, coarse, shown, services, zoom=zoom)
        return _no_store({"groups": [], "areas": areas, "level": view, "max": top, "forced": True})
    limit = ADMIN_MAX_ROWS if view == "points" else MAX_ROWS
    if view == "points":
        pass  # single operators, whatever the zoom or how many
    elif mode == "areas" and boundaries.ready():
        # Counties, then ZIP codes, shaded by count; single markers from Config's zoom (and
        # only while a view holds no more than MAX_ROWS).
        if zoom < cfg["marker_zoom"] or wide or query[MAX_ROWS : MAX_ROWS + 1].exists():
            kind = "zip" if zoom >= cfg["zip_zoom"] else "county"
            coarse = zoom < 7 if kind == "county" else zoom < 10
            areas, top = boundaries.shapes(kind, box, coarse, shown, services, zoom=zoom)
            return _no_store({"groups": [], "areas": areas, "level": kind, "max": top})
    elif mode != "off" and (wide or query[MAX_ROWS : MAX_ROWS + 1].exists()):
        # Count bubbles (also "areas" before the boundaries are loaded).
        return _clusters(box, shown, services)
    rows = list(
        query.only(
            "usi", "service", "callsign", "name", "operator_class", "applicant_type",
            "trustee_callsign", "street", "po_box", "po_box_address", "city", "state", "zip_code",
            "expires",
            "location", "precision", "raw_key", "geocode_source",
        )[: limit + 1]  # unordered: the database can stop at the limit
    )  # fmt: skip
    fix = ""
    if is_admin(request.user) and settings.ADMIN_BASE_URL:
        fix = f"{settings.ADMIN_BASE_URL}/config/uls/address/"
    groups = {}
    for lic in rows[:limit]:
        spot = (round(lic.location.y, 5), round(lic.location.x, 5))
        g = groups.setdefault(
            spot,
            {
                "lat": spot[0],
                "lon": spot[1],
                "approx": lic.precision == Precision.ZIP,
                "ops": [],
                "fix": f"{fix}{lic.raw_key}/" if fix else "",
            },
        )
        g["ops"].append(operator_json(lic))
        if lic.geocode_source == "geoapify":
            g["credit"] = "geoapify"  # its free plan asks for credit where results show
    for g in groups.values():
        g["ops"].sort(key=lambda o: o["call"])
    return _no_store({
        "groups": list(groups.values()), "truncated": len(rows) > limit, "limit": limit,
    })  # fmt: skip


def _no_store(data):
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


def _clusters(box, shown, services):
    """Operators in a wide view as count bubbles: a grid of about GRID cells across, each
    bubble at its operators' average position. The grid is aligned to whole cells, so views
    that pan a little share a cached answer."""
    from django.core.cache import cache
    from django.db import connection

    west, south, east, north = box
    size = max(east - west, north - south) / GRID
    g = 2 ** round(math.log2(size))  # a power of two, so nearby zooms reuse cells
    w, s_, e, n = (
        math.floor(west / g) * g, math.floor(south / g) * g,
        math.ceil(east / g) * g, math.ceil(north / g) * g,
    )  # fmt: skip
    key = f"uls:clusters:{g}:{w}:{s_}:{e}:{n}:{','.join(shown)}:{','.join(services)}"
    data = cache.get(key)
    if data is None:
        with connection.cursor() as cursor:
            cursor.execute(
                CLUSTER_SQL,
                {"w": w, "s": s_, "e": e, "n": n, "g": g, "shown": list(shown),
                 "services": list(services)},
            )  # fmt: skip
            clusters = [
                {"n": count, "lat": round(lat, 5), "lon": round(lon, 5), "gmrs": gmrs,
                 "approx": approx}
                for count, lat, lon, gmrs, approx in cursor.fetchall()
            ]  # fmt: skip
        data = {"groups": [], "clusters": clusters, "total": sum(c["n"] for c in clusters)}
        cache.set(key, data, CLUSTER_CACHE)
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


MAX_CHECKS = 100


@require_GET
def callsign_checks(request):
    """FCC marks for callsigns in map pop-ups (?c=KD4SAM,W4ABC-9): {callsign: {state, title,
    mark} or null}. Public, like the license data itself (apps.uls.verify)."""
    from .verify import prime

    calls = [c[:12] for c in request.GET.get("c", "").split(",") if c.strip()]
    found = prime(calls[:MAX_CHECKS])
    response = JsonResponse({c: v.as_dict() for c, v in found.items()})
    response["Cache-Control"] = "public, max-age=300"
    return response
