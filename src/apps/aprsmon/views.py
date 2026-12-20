"""The APRS monitor's read-only API (FR-168, FR-169), called only by app servers.

Every call carries `Authorization: Bearer <site key>`; the key is looked up by its sha256,
and the site it belongs to only ever gets stations inside its own area. The one write is
PUT /v1/config, where a site sends its settings (FR-169), checked against the owner's limits.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from functools import wraps

from django.contrib.gis.geos import GEOSException, GEOSGeometry, MultiPolygon, Polygon
from django.db import connection
from django.db.models import Min, Q, Sum
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import follow, limits, power
from .classify import STATION_KINDS
from .keys import PREFIX as KEY_PREFIX
from .keys import hash_key
from .models import (
    HISTORY_MODES,
    HourCount,
    Message,
    Monitor,
    Position,
    Recent,
    Signal,
    Site,
    Station,
    Telemetry,
    Weather,
    WeatherObs,
)

MAX_STATIONS = 5000
MAX_TRACK = 2000
CALLSIGN = re.compile(r"^[A-Za-z0-9 .#*_/-]{1,9}$")


def _site_for(request):
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    key = header[7:].strip()
    if not key.startswith(KEY_PREFIX):
        return None
    return Site.objects.filter(key_hash=hash_key(key)).first()


def site_key_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        site = _site_for(request)
        if site is None:
            return JsonResponse({"error": "unknown or missing site key"}, status=401)
        now = timezone.now()
        if site.last_seen_at is None or now - site.last_seen_at > timedelta(minutes=1):
            Site.objects.filter(pk=site.pk).update(last_seen_at=now)
        request.site = site
        return view(request, *args, **kwargs)

    return csrf_exempt(wrapper)


def healthz(request):
    return JsonResponse({"ok": True})


def _bad(message):
    return JsonResponse({"error": message}, status=400)


def _area_km2(geom):
    with connection.cursor() as cur:
        cur.execute("SELECT ST_Area(ST_GeomFromEWKB(%s)::geography) / 1e6", [bytes(geom.ewkb)])
        return cur.fetchone()[0] or 0


@site_key_required
@require_http_methods(["PUT", "POST"])
def config(request):
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return _bad("body is not JSON")
    if not isinstance(body, dict):
        return _bad("body must be an object")
    version = str(body.get("version", ""))[:64]
    history = body.get("history", "full")
    if history not in HISTORY_MODES:
        return _bad(f"history must be one of {', '.join(HISTORY_MODES)}")
    store = body.get("store") or {}
    if not isinstance(store, dict) or any(
        k not in STATION_KINDS or v not in HISTORY_MODES for k, v in store.items()
    ):
        return _bad("store maps station kinds to full, latest or off")
    try:
        retention = int(body.get("retention_hours", limits.max_retention_hours()))
        margin = float(body.get("margin_km", 0))
        idle = limits.idle_seconds([int(body.get("idle_seconds", limits.idle_seconds()))])
    except (TypeError, ValueError):
        return _bad("retention_hours and margin_km must be numbers")
    retention = max(1, min(retention, limits.max_retention_hours()))

    area = None
    if body.get("area"):
        try:
            geom = GEOSGeometry(json.dumps(body["area"]), srid=4326)
        except (GEOSException, ValueError, TypeError):
            return _bad("area must be GeoJSON")
        if isinstance(geom, Polygon):
            geom = MultiPolygon(geom, srid=4326)
        if not isinstance(geom, MultiPolygon) or not geom.valid:
            return _bad("area must be a valid Polygon or MultiPolygon")
        if _area_km2(geom) > limits.max_area_km2():
            return _bad(f"area is larger than this monitor allows ({limits.max_area_km2()} km²)")
        area = geom

    lists = {}
    raw_messages = body.get("messages") or {}
    if not isinstance(raw_messages, dict):
        return _bad("messages is {to: [...], from: [...]}")
    for name, value in (("follow", body.get("follow")), ("watch", body.get("watch")),
                        ("messages.to", raw_messages.get("to")),
                        ("messages.from", raw_messages.get("from"))):  # fmt: skip
        cleaned = follow.clean(value or [])
        if cleaned is None:
            return _bad(f"{name} is a list of callsigns")
        if len(cleaned) > follow.MAX_FOLLOWED:
            return _bad(f"{name} has more than {follow.MAX_FOLLOWED} callsigns")
        lists[name] = cleaned

    site = request.site
    site.config = {
        "follow": lists["follow"],
        "watch": lists["watch"],
        "messages": {"to": lists["messages.to"], "from": lists["messages.from"]},
        "bulletins": bool(body.get("bulletins")),
        "weather": body.get("weather") if body.get("weather") in HISTORY_MODES else "latest",
        "telemetry": bool(body.get("telemetry")),
        "power": power.settings(body),
        "history": history,
        "store": store,
        "retention_hours": retention,
        "measure_only": bool(body.get("measure_only", True)),
        "margin_km": margin,
        "idle_seconds": idle,
    }
    site.config_version = version
    site.area = area
    site.save(update_fields=["config", "config_version", "area"])
    return JsonResponse(
        {"applied_version": version, "retention_hours": retention, "limits": limits.summary()}
    )


def _iso(dt):
    return dt.astimezone(UTC).isoformat() if dt else None


@site_key_required
def status(request):
    monitor = Monitor.objects.filter(id=1).first() or Monitor()
    now = timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    last_hour = HourCount.objects.filter(site=request.site, hour__gte=hour - timedelta(hours=1))
    totals = last_hour.aggregate(n=Sum("packets"), first=Min("first_at"))
    packets = totals["n"] or 0
    since = max(hour - timedelta(hours=1), totals["first"] or now)
    seconds = max((now - since).total_seconds(), 1)
    fresh = monitor.updated_at and now - monitor.updated_at < timedelta(minutes=2)
    return JsonResponse(
        {
            "connected": bool(monitor.connected and fresh),
            "server": monitor.server,
            "filter": monitor.filter,
            "detail": monitor.detail,
            "packets_per_second": monitor.packets_per_second,
            "site_packets_per_second": round(packets / seconds, 2),
            "last_packet_at": _iso(monitor.last_packet_at),
            "started_at": _iso(monitor.started_at),
            "updated_at": _iso(monitor.updated_at),
            "db_bytes": monitor.db_bytes,
            "capped_at": _iso(monitor.capped_at),
            "config_version": request.site.config_version,
            "stations": Station.objects.filter(location__intersects=request.site.area).count()
            if request.site.area
            else 0,
            "limits": limits.summary(),
        }
    )


def _station_json(s):
    return {
        "callsign": s.callsign,
        "owner": s.owner,
        "lat": round(s.location.y, 5),
        "lon": round(s.location.x, 5),
        "kind": s.kind,
        "packet_kind": s.packet_kind,
        "symbol": s.symbol,
        "course": s.course,
        "speed_kt": s.speed_kt,
        "altitude_ft": s.altitude_ft,
        "ambiguity": s.ambiguity,
        "phg": s.phg,
        "comment": s.comment,
        "status": s.status_text,
        "freq": s.freq,
        "tone": s.tone,
        "offset_khz": s.offset_khz,
        "freq_at": _iso(s.freq_at),
        "mice_status": s.mice_status,
        "device": s.device,
        "via_rf": s.via_rf,
        "igate": s.igate,
        "first_heard": _iso(s.first_heard),
        "last_heard": _iso(s.last_heard),
        "last_moved": _iso(s.last_moved),
    }


def _bbox(text):
    try:
        west, south, east, north = (float(x) for x in text.split(","))
    except ValueError:
        return None
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south < north <= 90):
        return None
    return Polygon.from_bbox((west, south, east, north))


def _retention(site):
    return int((site.config or {}).get("retention_hours") or limits.max_retention_hours())


@site_key_required
def stations(request):
    site = request.site
    if site.area is None:
        return JsonResponse({"stations": [], "truncated": False})
    qs = Station.objects.filter(location__intersects=site.area)
    if request.GET.get("bbox"):
        box = _bbox(request.GET["bbox"])
        if box is None:
            return _bad("bbox is west,south,east,north")
        box.srid = 4326
        qs = qs.filter(location__intersects=box)
    try:
        minutes = int(request.GET.get("since", 0)) or _retention(site) * 60
    except ValueError:
        return _bad("since is minutes")
    qs = qs.filter(last_heard__gte=timezone.now() - timedelta(minutes=minutes))
    kinds = [k for k in request.GET.get("kinds", "").split(",") if k in STATION_KINDS]
    if kinds:
        qs = qs.filter(kind__in=kinds)
    rows = list(qs.order_by("-last_heard")[: MAX_STATIONS + 1])
    return JsonResponse(
        {
            "stations": [_station_json(s) for s in rows[:MAX_STATIONS]],
            "truncated": len(rows) > MAX_STATIONS,
        }
    )


@site_key_required
def station(request, callsign):
    site = request.site
    if not CALLSIGN.match(callsign) or site.area is None:
        return JsonResponse({"error": "not found"}, status=404)
    found = Station.objects.filter(callsign=callsign, location__intersects=site.area).first()
    if found is None:
        return JsonResponse({"error": "not found"}, status=404)
    since = timezone.now() - timedelta(hours=_retention(site))
    track = Position.objects.filter(callsign=callsign, heard_at__gte=since).order_by("heard_at")
    points = [
        [round(p.location.y, 5), round(p.location.x, 5), _iso(p.heard_at)]
        for p in track[:MAX_TRACK]
    ]
    out = {"station": _station_json(found), "track": points}
    tele = Telemetry.objects.filter(callsign=callsign).first()
    if tele is not None:
        out["telemetry"] = decode_telemetry(tele.values, tele.bits, tele.defs)
        out["telemetry_at"] = _iso(tele.heard_at)
    return JsonResponse(out)


def decode_telemetry(values, bits, defs):
    """[{name, value, unit}] for the analog channels (EQNS a·x² + b·x + c applied) and the
    bits that have names (BITS sense: the bit's "on" value)."""
    defs = defs or {}
    parm, unit = defs.get("parm") or [], defs.get("unit") or []
    eqns = defs.get("eqns") or [[0, 1, 0]] * 5
    out = []
    for i, raw in enumerate((values or [])[:5]):
        if raw is None:
            continue
        a, b, c = eqns[i] if i < len(eqns) else (0, 1, 0)
        name = parm[i] if i < len(parm) and parm[i] else f"Channel {i + 1}"
        out.append({"name": name, "value": round(a * raw * raw + b * raw + c, 3),
                    "unit": unit[i] if i < len(unit) else ""})  # fmt: skip
    sense = defs.get("bits") or "11111111"
    for i, bit in enumerate(bits or ""):
        name = parm[5 + i] if 5 + i < len(parm) else ""
        if name:
            label = unit[5 + i] if 5 + i < len(unit) and unit[5 + i] else ""
            on = bit == sense[i] if i < len(sense) else bit == "1"
            out.append({"name": name, "value": "on" if on else "off", "unit": label})
    return out


def _wx_json(w):
    return {
        "callsign": w.callsign, "lat": round(w.location.y, 5), "lon": round(w.location.x, 5),
        "heard_at": _iso(w.heard_at), "via_rf": w.via_rf, "wind_dir": w.wind_dir,
        "wind_mph": w.wind_mph, "gust_mph": w.gust_mph, "temp_f": w.temp_f,
        "rain_1h": w.rain_1h, "rain_24h": w.rain_24h, "rain_midnight": w.rain_midnight,
        "humidity": w.humidity, "pressure_mb": w.pressure_mb,
    }  # fmt: skip


@site_key_required
def power_signs(request):
    """This site's possible power-outage and coverage signs (FR-179), as of the listener's
    last look (every 5 minutes)."""
    rows = Signal.objects.filter(site=request.site).order_by("kind", "callsign")
    return JsonResponse({"signals": [
        {"kind": s.kind, "callsign": s.callsign,
         "lat": round(s.location.y, 5) if s.location else None,
         "lon": round(s.location.x, 5) if s.location else None,
         "area": json.loads(s.area.geojson) if s.area else None,
         "since": _iso(s.since), "detail": s.detail}
        for s in rows[:2000]
    ]})  # fmt: skip


@site_key_required
def weather(request):
    """The latest weather of stations inside this site's area (and the bbox), heard in the
    last 3 hours; or one station's history with ?history=<callsign> (FR-178)."""
    site = request.site
    if site.area is None:
        return JsonResponse({"weather": []})
    call = request.GET.get("history", "")
    if call:
        if not CALLSIGN.match(call):
            return _bad("history is a callsign")
        latest = Weather.objects.filter(callsign=call, location__intersects=site.area).first()
        if latest is None:
            return JsonResponse({"history": []})
        since = timezone.now() - timedelta(hours=24)
        rows = WeatherObs.objects.filter(callsign=call, heard_at__gte=since).order_by("heard_at")
        return JsonResponse({"history": [
            {"heard_at": _iso(o.heard_at), "temp_f": o.temp_f, "wind_mph": o.wind_mph,
             "gust_mph": o.gust_mph, "wind_dir": o.wind_dir}
            for o in rows[:500]
        ]})  # fmt: skip
    qs = Weather.objects.filter(
        location__intersects=site.area, heard_at__gte=timezone.now() - timedelta(hours=3)
    )
    if request.GET.get("bbox"):
        box = _bbox(request.GET["bbox"])
        if box is None:
            return _bad("bbox is west,south,east,north")
        box.srid = 4326
        qs = qs.filter(location__intersects=box)
    rows = list(qs.order_by("-heard_at")[: MAX_STATIONS + 1])
    return JsonResponse({"weather": [_wx_json(w) for w in rows[:MAX_STATIONS]],
                         "truncated": len(rows) > MAX_STATIONS})  # fmt: skip


@site_key_required
def followed(request):
    """The latest positions of this site's followed callsigns (FR-174) heard inside its area
    in the last `since` minutes (default 15)."""
    site = request.site
    patterns = (site.config or {}).get("follow") or []
    if site.area is None or not patterns:
        return JsonResponse({"stations": []})
    try:
        minutes = max(1, min(int(request.GET.get("since", 15)), 24 * 60))
    except ValueError:
        return _bad("since is minutes")
    exact = [p for p in patterns if not p.endswith("-*")]
    bases = [p[:-2] for p in patterns if p.endswith("-*")]
    wanted = Q(callsign__in=exact + [f"{p}-0" for p in exact if "-" not in p])
    if bases:  # entries are [A-Z0-9] only (follow.PATTERN), so they're safe in a regex
        wanted |= Q(callsign__regex=rf"^({'|'.join(bases)})(-[0-9]{{1,2}})?$")
    rows = Station.objects.filter(
        wanted,
        owner="",  # not an object or item named like a callsign
        location__intersects=site.area,
        last_heard__gte=timezone.now() - timedelta(minutes=minutes),
    ).order_by("callsign")
    return JsonResponse({"stations": [_station_json(s) for s in rows[:MAX_STATIONS]]})


VOICE_KINDS = ("moving", "fixed", "other")  # people's stations, not objects or infrastructure


@site_key_required
def voice(request):
    """Stations inside this site's area that gave a voice frequency in their beacons (the
    frequency their radio is on, e.g. "146.940MHz T100 -060") in the last `since` minutes
    (default a day): the app's repeater "last used" (FR-62). `kinds`: which station kinds
    (moving, fixed, other; default all three)."""
    site = request.site
    if site.area is None:
        return JsonResponse({"stations": []})
    try:
        minutes = max(1, min(int(request.GET.get("since", 24 * 60)), 7 * 24 * 60))
    except ValueError:
        return _bad("since is minutes")
    kinds = [k for k in request.GET.get("kinds", "").split(",") if k in VOICE_KINDS]
    rows = (
        Station.objects.filter(
            location__intersects=site.area,
            kind__in=kinds or VOICE_KINDS,
            owner="",
            freq_at__gte=timezone.now() - timedelta(minutes=minutes),
        )
        .exclude(freq="")
        .order_by("-freq_at")
    )
    return JsonResponse({
        "stations": [
            {
                "callsign": s.callsign,
                "lat": round(s.location.y, 5),
                "lon": round(s.location.x, 5),
                "kind": s.kind,
                "freq": s.freq,
                "tone": s.tone,
                "offset_khz": s.offset_khz,
                "via_rf": s.via_rf,
                "freq_at": _iso(s.freq_at),
            }
            for s in rows[:MAX_STATIONS]
        ]
    })  # fmt: skip


MAX_MESSAGES = 500
EMERGENCY_STATUSES = ("Emergency", "Priority")


@site_key_required
def messages(request):
    """This site's kept messages and bulletins (FR-175 to FR-177) heard (or heard again) since
    `since` (ISO time; default the last hour), oldest first, up to 500 at a time: the app
    pages through with the last one's last_heard."""
    site = request.site
    text = request.GET.get("since", "")
    try:
        since = datetime.fromisoformat(text) if text else timezone.now() - timedelta(hours=1)
    except ValueError:
        return _bad("since is an ISO time")
    if timezone.is_naive(since):
        since = since.replace(tzinfo=UTC)
    rows = Message.objects.filter(site_ids__contains=[site.pk], last_heard__gte=since).order_by(
        "last_heard", "id"
    )[:MAX_MESSAGES]
    return JsonResponse({"messages": [
        {"id": m.id, "kind": m.kind, "source": m.source, "addressee": m.addressee,
         "text": m.text, "msgno": m.msgno, "via_rf": m.via_rf, "igate": m.igate,
         "first_heard": _iso(m.first_heard), "last_heard": _iso(m.last_heard),
         "heard_count": m.heard_count}
        for m in rows
    ]})  # fmt: skip


@site_key_required
def emergencies(request):
    """Stations in this site's area whose Mic-E status is Emergency or Priority, heard in the
    last 15 minutes (for the app's Slack post, FR-173)."""
    site = request.site
    if site.area is None:
        return JsonResponse({"stations": []})
    rows = Station.objects.filter(
        location__intersects=site.area,
        mice_status__in=EMERGENCY_STATUSES,
        last_heard__gte=timezone.now() - timedelta(minutes=15),
    ).order_by("callsign")[:100]
    return JsonResponse({"stations": [_station_json(s) for s in rows]})


@site_key_required
def census(request):
    """What's in the feed (FR-171) for this site's area, plus packets with no position."""
    try:
        hours = max(1, min(int(request.GET.get("hours", 24)), limits.max_retention_hours()))
    except ValueError:
        return _bad("hours is a number")
    now = timezone.now()
    since = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=hours - 1)
    qs = HourCount.objects.filter(hour__gte=since).filter(site=request.site) | (
        HourCount.objects.filter(hour__gte=since, site__isnull=True)
    )
    rows = (
        qs.values("packet_kind", "station_kind", "via_rf", "site")
        .annotate(packets=Sum("packets"), history_rows=Sum("history_rows"))
        .order_by()
    )
    # Since the first packet counted (not the start of its hour), for honest rates.
    first = qs.aggregate(first=Min("first_at"))["first"]
    seconds = (now - first).total_seconds() if first else 0
    return JsonResponse(
        {
            "since": _iso(first),
            "seconds": round(seconds),
            "rows": [
                {
                    "packet_kind": r["packet_kind"],
                    "station_kind": r["station_kind"],
                    "via_rf": r["via_rf"],
                    "positioned": r["site"] is not None,
                    "packets": r["packets"],
                    "history_rows": r["history_rows"],
                }
                for r in rows
            ],
        }
    )


@site_key_required
def recent(request):
    row = Recent.objects.filter(id=1).first()
    site_id = request.site.pk
    lines = [
        line for line, sites in (row.lines if row else []) if sites is None or site_id in sites
    ]
    return JsonResponse({"lines": lines, "updated_at": _iso(row.updated_at if row else None)})
