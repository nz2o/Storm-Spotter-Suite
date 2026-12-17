"""The Radio operators map layer (FR-10): amateur (and, if kept, GMRS) licensees' FCC mailing
addresses, for the area in view. Public FCC data; who sees the layer is Config's choice
(default: signed-in users)."""

from django.conf import settings
from django.contrib.gis.geos import Polygon
from django.http import JsonResponse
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
MAX_SPAN = 3.0  # degrees: wider than this, the layer asks to zoom in
MAX_ROWS = 3000
MIN_ZOOM = 9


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
        "ulsMinZoom": MIN_ZOOM,
        "ulsServices": [[s, config.SERVICE_LABELS[s]] for s in kept],
        "ulsLabel": "Amateur operators (FCC)"
        if kept == ["amateur"]
        else "GMRS licensees (FCC)"
        if kept == ["gmrs"]
        else "Radio operators (FCC: amateur, GMRS)",
    }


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
        "state": lic.state,
        "expires": lic.expires.isoformat() if lic.expires else "",
        "usi": lic.usi,
    }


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
    if east - west > MAX_SPAN or north - south > MAX_SPAN:
        return JsonResponse({"groups": [], "zoomIn": True})
    shown = [Precision.ADDRESS, Precision.PINNED]
    if cfg["show_approximate"]:
        shown.append(Precision.ZIP)
    rows = list(
        License.objects.filter(
            location__within=Polygon.from_bbox(box),
            precision__in=shown,
            service__in=config.services(cfg),
        ).only(
            "usi", "service", "callsign", "name", "operator_class", "applicant_type",
            "trustee_callsign", "city", "state", "expires", "location", "precision", "raw_key",
        ).order_by("callsign")[: MAX_ROWS + 1]
    )  # fmt: skip
    fix = ""
    if is_admin(request.user) and settings.ADMIN_BASE_URL:
        fix = f"{settings.ADMIN_BASE_URL}/config/uls/address/"
    groups = {}
    for lic in rows[:MAX_ROWS]:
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
    response = JsonResponse({"groups": list(groups.values()), "truncated": len(rows) > MAX_ROWS})
    response["Cache-Control"] = "no-store"
    return response
