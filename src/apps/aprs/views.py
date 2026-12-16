"""The live map's APRS layer (FR-173): stations from the APRS monitor, for the area in view,
filtered by Config → APRS → Who shows. APRS is public and unauthenticated, so everything is
labelled "via APRS" and internet-only positions are marked as such."""

import re

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from apps.aprsmon import symbols
from apps.core.cache import cached_json

from . import client, config

INFRASTRUCTURE = {"weather", "digipeater", "igate"}
CALLSIGN = re.compile(r"^[A-Za-z0-9 .#*_/-]{1,9}$")
CACHE_SECONDS = 15


# Map glyphs: by symbol where it says more than the kind does, else by kind.
SYMBOL_ICONS = {
    "/'": "🛩",
    "/^": "✈",
    "\\^": "✈",
    "/X": "🚁",
    "/O": "🎈",
    "/s": "🚤",
    "/Y": "⛵",
    "\\s": "🚢",
    "/C": "🛶",
    "/b": "🚲",
    "/[": "🚶",
    "/<": "🏍",
    "/a": "🚑",
    "/f": "🚒",
    "/!": "🚓",
    "/P": "🚓",
    "/U": "🚌",
    "/k": "🛻",
    "/u": "🚚",
    "/v": "🚐",
    "/R": "🚐",
    "/=": "🚂",
    "/e": "🐎",
    "/h": "🏥",
    "/o": "🏛",
    "/c": "⛺",
    "/+": "➕",
    "/r": "🗼",
    "/W": "🌩",
    "\\W": "🌩",
}
KIND_ICONS = {
    "moving": "🚗", "fixed": "🏠", "weather": "🌡", "digipeater": "📶", "igate": "📡",
    "object": "🔷", "other": "•",
}  # fmt: skip


def icon(symbol, kind):
    return SYMBOL_ICONS.get(symbol[:2]) or KIND_ICONS.get(kind, "•")


MEMBERS_ONLY = {"registered", "net"}  # these would show who belongs to the site


def enabled(user=None):
    """Whether this viewer gets the layer. "Registered users" and "net participants" would
    tell an anonymous visitor which callsigns belong to this site, so they need a sign-in;
    the other choices show only what APRS-IS already shows the world."""
    cfg = config.get()
    if not (cfg["enabled"] and client.configured()):
        return False
    if cfg["who_shows"] in MEMBERS_ONLY:
        return bool(user is not None and user.is_authenticated)
    return True


def base(callsign):
    return (callsign or "").split("-")[0].strip().upper()


def _registered():
    from apps.accounts.models import User

    rows = User.objects.filter(approval_status=User.Approval.APPROVED, is_active=True)
    return {base(c) for c in rows.exclude(callsign__isnull=True).values_list("callsign", flat=True)}


def _net_participants():
    from apps.nets.models import Net, Station

    rows = Station.objects.filter(net__status__in=Net.OPEN, checked_out_at__isnull=True)
    return {base(c) for c in rows.exclude(callsign="").values_list("callsign", flat=True)}


def _filter(stations, who):
    """Apply Who shows. An object or item counts as its owner's (the station that sent it)."""
    if who == "all":
        return stations
    if who == "no_infra":
        return [s for s in stations if s["kind"] not in INFRASTRUCTURE]
    allowed = _registered() if who == "registered" else _net_participants()
    return [s for s in stations if base(s.get("owner") or s["callsign"]) in allowed]


def _shape(s):
    """What the map needs, with readable labels added."""
    emergency = s.get("mice_status") in ("Emergency", "Priority")
    return {
        "call": s["callsign"],
        "owner": s.get("owner") or "",
        "lat": s["lat"],
        "lon": s["lon"],
        "kind": s["kind"],
        "icon": icon(s.get("symbol", ""), s["kind"]),
        "symbol": symbols.describe(s.get("symbol", "")[:1], s.get("symbol", "")[1:2]),
        "course": s.get("course"),
        "speed": s.get("speed_kt"),
        "alt": s.get("altitude_ft"),
        "comment": s.get("comment") or "",
        "status": s.get("status") or "",
        "freq": s.get("freq") or "",
        "tone": s.get("tone") or "",
        "offset": s.get("offset_khz"),
        "mice": s.get("mice_status") or "",
        "device": s.get("device") or "",
        "rf": bool(s.get("via_rf")),
        "igate": s.get("igate") or "",
        "heard": s.get("last_heard"),
        "ambiguity": s.get("ambiguity") or 0,
        "emergency": "emergency"
        if s.get("mice_status") == "Emergency"
        else ("priority" if emergency else ""),
    }


def _bbox(text):
    try:
        west, south, east, north = (float(x) for x in text.split(","))
    except ValueError:
        return None
    # Rounded outward to 0.5°, so nearby views share a cached answer.
    out = [
        max(-180.0, (west * 2 // 1) / 2),
        max(-90.0, (south * 2 // 1) / 2),
        min(180.0, -((-east * 2) // 1) / 2),
        min(90.0, -((-north * 2) // 1) / 2),
    ]
    return ",".join(f"{v:g}" for v in out) if out[0] < out[2] and out[1] < out[3] else None


@require_GET
def map_aprs(request):
    if not enabled(request.user):
        return JsonResponse({"off": True})
    cfg = config.get()
    box = _bbox(request.GET.get("bbox", "")) or ""

    def produce():
        try:
            data = client.get("/v1/stations", {"bbox": box} if box else None) or {}
        except client.MonitorUnavailable:
            return None
        rows = _filter(data.get("stations", []), cfg["who_shows"])
        return {"stations": [_shape(s) for s in rows], "truncated": data.get("truncated", False)}

    data = cached_json(f"map:aprs:{cfg['who_shows']}:{box}", CACHE_SECONDS, produce)
    if data is None:
        return JsonResponse({"stations": [], "error": "APRS isn't available right now"})
    add_photos(request.user, data["stations"])
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def map_aprs_station(request, callsign):
    """One station and its trail, if Who shows lets it be seen."""
    if not enabled(request.user) or not CALLSIGN.match(callsign):
        return JsonResponse({"error": "not found"}, status=404)
    try:
        data = client.get(f"/v1/station/{callsign}")
    except client.MonitorUnavailable:
        return JsonResponse({"error": "APRS isn't available right now"}, status=503)
    if not data or not _filter([data["station"]], config.get()["who_shows"]):
        return JsonResponse({"error": "not found"}, status=404)
    shaped = _shape(data["station"])
    add_photos(request.user, [shaped])
    response = JsonResponse({"station": shaped, "track": data.get("track", [])})
    response["Cache-Control"] = "no-store"
    return response


PERSON_KINDS = {"moving", "fixed", "other"}  # not weather stations, digipeaters, objects


def add_photos(viewer, stations):
    """A registered person's APRS station gets their profile photo as its icon, for a signed-in
    viewer allowed to see it (their Who sees my profile). The cached answer is shared, so this
    is added per request; anonymous viewers never get photos."""
    if viewer is None or not viewer.is_authenticated:
        return
    calls = {base(s["call"]) for s in stations if s.get("kind") in PERSON_KINDS}
    if not calls:
        return
    from apps.accounts.avatars import map_photos
    from apps.accounts.models import User

    people = list(
        User.objects.filter(
            approval_status=User.Approval.APPROVED, is_active=True, callsign__in=calls
        )
    )
    photos = map_photos(viewer, people)
    by_call = {u.callsign.upper(): photos[u.pk] for u in people if u.pk in photos}
    for s in stations:
        if s.get("kind") in PERSON_KINDS and base(s["call"]) in by_call:
            s["photo"] = by_call[base(s["call"])]


def map_config(user=None):
    """What the home and net maps need for the APRS layer; nothing while it's off."""
    if not enabled(user):
        return {}
    from django.urls import reverse

    return {
        "aprsUrl": reverse("map-aprs"),
        "aprsStationUrl": reverse("map-aprs-station", args=["CALL"]).replace("CALL/", ""),
        "aprsDefaultOn": config.get()["layer_default_on"],
    }
