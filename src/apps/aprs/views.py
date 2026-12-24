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
    if cfg["measure_only"]:
        # Measure only stores nothing, so the layer is empty: say why under it.
        data = {**data, "note": (
            "Measure only is on (Config → APRS): stations are counted, not stored, so none show."
            if request.user.is_staff else "APRS stations aren't being collected yet."
        )}  # fmt: skip
    add_photos(request.user, data["stations"])
    from apps.uls.verify import flag_bad

    flag_bad([s for s in data["stations"] if not s["owner"]], key="call")  # objects: no badge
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
    out = {"station": shaped, "track": data.get("track", [])}
    if data.get("telemetry"):
        out["telemetry"], out["telemetryAt"] = data["telemetry"], data.get("telemetry_at")
    response = JsonResponse(out)
    response["Cache-Control"] = "no-store"
    return response


# --- APRS power and coverage (FR-179) ----------------------------------------------------


@require_GET
def map_aprs_power(request):
    """Possible power-outage and coverage signs, for the map layer."""
    if not enabled(request.user):
        return JsonResponse({"off": True})

    def produce():
        from . import power

        found = power.signals()
        return None if found is None else {"signals": found}

    data = cached_json("map:aprspower", WX_CACHE_SECONDS, produce)
    if data is None:
        return JsonResponse({"signals": [], "error": "APRS isn't available right now"})
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


# --- APRS weather (FR-178) ----------------------------------------------------------------

WX_CACHE_SECONDS = 30


def _wx_on(user):
    return enabled(user) and config.get()["weather"] != "off"


@require_GET
def map_aprs_weather(request):
    """APRS weather stations (CWOP and others) in view: the latest reading of each."""
    if not _wx_on(request.user):
        return JsonResponse({"off": True})
    box = _bbox(request.GET.get("bbox", "")) or ""

    def produce():
        try:
            data = client.get("/v1/weather", {"bbox": box} if box else None) or {}
        except client.MonitorUnavailable:
            return None
        return {"weather": data.get("weather", []), "truncated": data.get("truncated", False)}

    data = cached_json(f"map:aprswx:{box}", WX_CACHE_SECONDS, produce)
    if data is None:
        return JsonResponse({"weather": [], "error": "APRS isn't available right now"})
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def map_aprs_weather_history(request, callsign):
    """One weather station's last 24 hours (with history kept)."""
    if not _wx_on(request.user) or not CALLSIGN.match(callsign):
        return JsonResponse({"history": []}, status=404)
    try:
        data = client.get("/v1/weather", {"history": callsign}) or {}
    except client.MonitorUnavailable:
        data = {}
    return JsonResponse({"history": data.get("history", [])})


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
        **_wx_config(user),
        "aprsPowerUrl": reverse("map-aprs-power"),
        "aprsPowerDefaultOn": config.get()["power"]["layer_default_on"],
    }


def _wx_config(user):
    cfg = config.get()
    if cfg["weather"] == "off":
        return {}
    from django.urls import reverse

    return {
        "aprsWxUrl": reverse("map-aprs-weather"),
        "aprsWxHistoryUrl": reverse("map-aprs-weather-history", args=["CALL"]).replace("CALL/", "")
        if cfg["weather"] == "full"
        else "",
        "aprsWxDefaultOn": cfg["weather_layer_default_on"],
    }


# --- APRS messages and bulletins (FR-175 to FR-177) ------------------------------------------

MESSAGE_ROWS = 200


def message_tabs(user, cfg=None):
    """[(key, label)] of the tabs this person has on the APRS messages page."""
    from apps.accounts.models import UserPresence

    from . import messages
    from .models import AprsMessage

    cfg = cfg or config.get()
    if not cfg["enabled"] or not getattr(user, "is_authenticated", False) or not user.is_approved:
        return []
    choice = UserPresence.objects.filter(user=user).values_list("aprs_messages", flat=True).first()
    tabs = []
    if choice in ("to", "both") or AprsMessage.objects.filter(to_user=user).exists():
        tabs.append(("to", "To me"))
    if choice in ("from", "both") or AprsMessage.objects.filter(from_user=user).exists():
        tabs.append(("from", "From me"))
    if messages.watched_for(user, cfg):
        tabs.append(("watched", "Watched callsigns"))
    if cfg["bulletins"]["on"] and cfg["bulletins"]["show"]:
        tabs.append(("bulletins", "Bulletins"))
    return tabs


def tab_rows(user, tab, cfg, call="", since=None):
    from django.db.models import Q

    from . import messages
    from .models import AprsMessage

    if tab == "to":
        q = Q(to_user=user)
    elif tab == "from":
        q = Q(from_user=user)
    elif tab == "watched":
        calls = messages.watched_for(user, cfg)
        q = Q(watched_call__in=[call] if call in calls else calls)
    elif tab == "bulletins" and cfg["bulletins"]["on"] and cfg["bulletins"]["show"]:
        q = Q(kind="bulletin")
    else:
        q = Q(pk__in=[])
    rows = AprsMessage.objects.filter(q)
    if since is not None:
        rows = rows.filter(last_heard__gte=since)
    return list(rows.order_by("-first_heard")[:MESSAGE_ROWS])


def messages_page(request):
    """APRS messages: to and from me, watched callsigns, bulletins (htmx refreshes the list)."""
    from django.contrib.auth.views import redirect_to_login
    from django.http import Http404
    from django.shortcuts import render

    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    cfg = config.get()
    tabs = message_tabs(request.user, cfg)
    if not tabs:
        raise Http404("No APRS messages here.")
    keys = [k for k, _ in tabs]
    tab = request.GET.get("tab") if request.GET.get("tab") in keys else keys[0]
    from . import messages

    calls = messages.watched_for(request.user, cfg) if tab == "watched" else []
    call = request.GET.get("call", "").upper()
    context = {
        "tabs": tabs, "tab": tab, "calls": calls, "call": call if call in calls else "",
        "rows": tab_rows(request.user, tab, cfg, call),
        "bulletin_mode": tab == "bulletins",
    }  # fmt: skip
    template = "aprs/_messages.html" if request.headers.get("HX-Request") else "aprs/messages.html"
    return render(request, template, context)


def messages_recent(request):
    """The net page's APRS panel: the last 2 hours of watched-callsign messages this person
    may see, and bulletins (htmx partial)."""
    from datetime import timedelta

    from django.db.models import Q
    from django.http import HttpResponse
    from django.shortcuts import render
    from django.utils import timezone

    from . import messages
    from .models import AprsMessage

    cfg = config.get()
    if not message_tabs(request.user, cfg):
        return HttpResponse("")
    q = Q(pk__in=[])
    calls = messages.watched_for(request.user, cfg)
    if calls:
        q |= Q(watched_call__in=calls)
    if cfg["bulletins"]["on"] and cfg["bulletins"]["show"]:
        q |= Q(kind="bulletin")
    rows = AprsMessage.objects.filter(q, first_heard__gte=timezone.now() - timedelta(hours=2))
    return render(request, "aprs/_messages.html", {
        "rows": list(rows.order_by("-first_heard")[:20]), "compact": True,
    })  # fmt: skip
