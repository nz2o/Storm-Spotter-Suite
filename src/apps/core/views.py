import logging
import re
from pathlib import Path

import redis
from django.conf import settings
from django.db import connection
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.alerts import palettes as radar_palettes
from apps.alerts.models import Office
from apps.alerts.radar import MAP_PRODUCTS, MAP_SOURCES
from apps.alerts.radar import icao_prefixes as radar_icao_prefixes
from apps.aprs.views import map_config as aprs_map_config
from apps.nets.districts import catalog as district_catalog
from apps.placefiles.lists import catalog as place_list_catalog
from apps.placefiles.views import catalog as placefile_catalog
from apps.uls.views import check_config as callsign_check_config
from apps.uls.views import map_config as uls_map_config
from apps.whereabouts.views import map_config as people_map_config

from . import basemaps, layer_order, mapdata
from .partitions import missing_partitions

logger = logging.getLogger(__name__)


def my_places_config(user, request=None):
    """The viewer's own Home / Work (private; only ever in their own page), and their
    status / live tracking (me.js). The first map after signing in gets the person's
    "live tracking at sign-in" choice."""
    if not getattr(user, "is_authenticated", False):
        return {}
    from apps.accounts import places, presence

    sign_in = bool(request is not None and request.session.pop("sss_signed_in", False))
    return {
        "myPlaces": places.geojson(user),
        "myPlacesUrl": reverse("places-home"),
        "me": presence.map_config(user, sign_in=sign_in),
    }


def playback_config(user):
    """The map's playback (FR-98): offered to signed-in people."""
    from . import playback

    if not getattr(user, "is_authenticated", False):
        return {}
    cfg = playback.get()
    return {
        "playback": {
            "url": reverse("map-playback"),
            "maxHours": cfg["max_hours"],
            "maxDays": cfg["max_days"],
            "presets": [h for h in playback.WINDOW_PRESETS if h <= cfg["max_hours"]],
            "radar": cfg["radar"] != "off",
        }
    }


def home(request):
    config = {
        "dataUrl": reverse("map-data"),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        # Dark mode: a dark tile server if one is configured, else the light tiles darkened
        # in the browser.
        "tileUrlDark": settings.MAP_TILE_URL_DARK,
        "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK or settings.MAP_TILE_ATTRIBUTION,
        "radarInfoUrl": reverse("map-radar"),
        "spcUrl": reverse("map-spc"),
        "outlooksUrl": reverse("map-outlooks"),
        "obsUrl": reverse("map-obs"),
        "gaugesUrl": reverse("map-gauges"),
        "nwrUrl": reverse("map-nwr"),
        **aprs_map_config(request.user),
        **uls_map_config(request.user),
        **callsign_check_config(),
        **people_map_config(request.user),
        "spcViews": [[v[0], v[3]] for v in mapdata.SPC_VIEWS],
        "radarSitesUrl": reverse("map-radar-sites"),
        # Radars outside the lower 48 aren't K: PABC (Alaska), PHKI (Hawaii), TJUA, RKSG ...
        "radarIcaoPrefixes": radar_icao_prefixes(),
        "radarProducts": [
            {"id": key, "label": p["label"], "site": p["site"]} for key, p in MAP_PRODUCTS.items()
        ],
        "radarSources": [[key, label] for key, label in MAP_SOURCES.items()],
        "radarPalettes": radar_palettes.map_config(),
        "alertDetailUrl": reverse("alert-detail", args=[0]),
        "layerOrder": layer_order.get(),
        "basemaps": basemaps.for_map(),
        "placefiles": placefile_catalog(request.user),
        "placeLists": place_list_catalog(request.user),
        **playback_config(request.user),
        "districts": district_catalog(),
        "districtsPage": reverse("districts")
        if getattr(request.user, "is_approved", False)
        else "",
        "distressUrl": reverse("map-distress")
        if getattr(request.user, "is_authenticated", False)
        else "",
        "placeListsUrl": reverse("place-lists")
        if getattr(request.user, "is_authenticated", False)
        else "",
        "placefilesManageUrl": (
            reverse("places-placefiles") if request.user.is_authenticated else ""
        ),
        "radarOpacity": settings.RADAR_OPACITY,
        "center": list(_home_center()),
        "reportHours": list(mapdata.REPORT_HOURS),
        "defaultReportHours": mapdata.DEFAULT_REPORT_HOURS,
        "refreshSeconds": MAP_REFRESH_SECONDS,
    }
    from apps.reports import feed
    from apps.reports.access import can_see_details

    config["lsrDetailUrl"] = reverse("lsr-detail", args=[0])  # NWS LSRs are public
    config.update(my_places_config(request.user, request))
    if can_see_details(request.user):  # the full report popup (signed-in, approved)
        config["reportDetailUrl"] = reverse(
            "report-detail", args=["00000000-0000-0000-0000-000000000000"]
        )

    return render(
        request,
        "core/home.html",
        {
            "map_config": config,
            "filter_hours": feed.REPORT_HOURS,
            "filter_default_hours": feed.DEFAULT_HOURS,
            "filter_hazards": feed.hazard_choices(),
        },
    )


MAP_REFRESH_SECONDS = (30, 60, 120, 300)


def _home_center():
    office = Office.objects.filter(is_primary=True).exclude(boundary__isnull=True).first()
    if office is None:
        return (33.5, -86.8)
    c = office.boundary.centroid
    return (round(c.y, 4), round(c.x, 4))


@never_cache
@require_GET
def map_data(request):
    """Everything the live map draws, as GeoJSON (FR-7, 8, 55)."""
    from apps.reports.access import can_see_details
    from apps.reports.feed import ReportFilter

    return JsonResponse(
        mapdata.map_payload(
            ReportFilter.from_query(request.GET),
            reporters=request.user if can_see_details(request.user) else False,
            bbox=_bbox(request.GET.get("bbox")),
            viewer=request.user,
        )
    )


def _bbox(value):
    """'west,south,east,north' in degrees, or None if missing or not sensible."""
    try:
        west, south, east, north = (float(v) for v in (value or "").split(","))
    except ValueError:
        return None
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        return None
    return west, south, east, north


@require_GET
def map_spc(request):
    """One SPC outlook layer (?view=D1:cat, see mapdata.SPC_VIEWS) or, with ?view=md, the
    Mesoscale Discussions in effect. Public, like the rest of the map."""
    view = request.GET.get("view", "D1:cat")
    if view == "md":
        data = mapdata.spc_mds()
    else:
        data = mapdata.spc_outlook(view)
        if data is None:
            return JsonResponse({"error": "Unknown view."}, status=400)
    response = JsonResponse(data)
    response["Cache-Control"] = "max-age=60"
    return response


LEVEL3_KEY_RE = re.compile(r"^[A-Z]{3}_N0[CX]_\d{4}(_\d\d){5}$")
L2_STAMP_RE = re.compile(r"^\d{8}-\d{6}$")


@require_GET
def map_radar(request):
    """What the live map's radar layer should show for a product (and site)."""
    from apps.alerts import radar

    product = request.GET.get("product", "mosaic")
    site = request.GET.get("site")
    options = {
        "source": request.GET.get("source", "auto"),
        "palette": request.GET.get("palette") or None,
    }
    if site == "auto" and radar.MAP_PRODUCTS.get(product, {}).get("site"):
        info = _auto_radar(request.user, product, options)
        response = JsonResponse(info)
        # Worked out from where this person is (and their profile): never shared by a cache,
        # and asked again each time, so a new position or Home radar shows at once.
        response["Cache-Control"] = "private, no-cache"
        return response
    info = radar.map_radar(product, site, **options)
    response = JsonResponse(
        info, status=400 if "error" in info and "Unknown" in info["error"] else 200
    )
    response["Cache-Control"] = "public, max-age=15"  # rechecked while a scan is due
    return response


def _auto_radar(user, product, options):
    """The automatic radar site's picture: the first candidate with something current (a
    Home radar has no fallback). Adds site and autoWhy; {"autoNone": true} when there's
    nothing to go on, and the map uses the radar nearest its middle."""
    from apps.alerts import auto_radar, radar

    found = auto_radar.candidates(user)
    if not found:
        return {"autoNone": True}
    first_error = None
    for candidate in found:
        info = radar.map_radar(product, candidate.site, **options)
        if "error" not in info:
            if candidate is not found[0]:
                info["autoWhy"] = (
                    f"{candidate.why}; {radar.icao(found[0].site)} has nothing current"
                )
            else:
                info["autoWhy"] = candidate.why
            info["site"] = candidate.site
            info["autoHome"] = candidate.home
            return info
        first_error = first_error or info
    first_error["site"] = found[0].site
    first_error["autoWhy"] = found[0].why
    first_error["autoHome"] = found[0].home
    if found[0].home:
        first_error["error"] += " Your Home radar is set in your profile; clear it for automatic."
    return first_error


@require_GET
def map_radar_sites(request):
    """NEXRAD sites for the map's "pick a radar" mode."""
    from apps.alerts import radar

    try:
        sites = radar.radar_sites()
    except Exception:
        logger.warning("Radar site list unavailable", exc_info=True)
        sites = []
    response = JsonResponse({"sites": sites})
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def map_radar_l2_tile(request, site, stamp, moment, z, x, y):
    """One map tile of a Level II sweep (decoded when /map/radar/ chose it)."""
    from apps.alerts import radar

    if (
        moment not in radar.L2_COLORMAPS
        or not L2_STAMP_RE.match(stamp)
        or radar.valid_site(site) is None
        or not 0 <= z <= 16
        or not (0 <= x < 2**z and 0 <= y < 2**z)
    ):
        raise Http404
    from apps.alerts import palettes

    palette = palettes.get(moment, request.GET.get("p") or None)
    png = radar.l2_tile(site, stamp, moment, z, x, y, palette)
    if png is None:
        raise Http404  # sweep no longer cached; the map asks /map/radar/ again
    response = HttpResponse(png, content_type="image/png")
    response["Cache-Control"] = "public, max-age=3600"  # a scan never changes
    return response


@require_GET
def map_radar_image(request, key):
    """A Level III scan drawn as a map image (correlation coefficient)."""
    import httpx

    from apps.alerts import level3, palettes, radar

    if not LEVEL3_KEY_RE.match(key):
        raise Http404
    palette = palettes.get("ZDR" if "_N0X_" in key else "RHO", request.GET.get("p") or None)
    try:
        png, _meta = radar.level3_png(key, palette)
    except (httpx.HTTPError, level3.Level3Error, ValueError) as exc:
        logger.warning("Level III image %s unavailable: %s", key, exc)
        raise Http404 from exc
    response = HttpResponse(png, content_type="image/png")
    response["Cache-Control"] = "public, max-age=3600"  # a scan never changes
    return response


def _feed(alert, version):
    """(short label of the feed that first brought this message, the full source note)."""
    from apps.slack.blocks import source_note

    if alert.is_test:
        who = alert.test_by.get_username() if alert.test_by_id else "an administrator"
        return "Test", f"A test warning made in this app by {who}; not from the NWS."
    note = source_note(alert, version).removeprefix("📡 ") if version else ""
    return ("NWWS-OI" if note.startswith("Via NWWS-OI") else "NWS API"), note


def _alert_rows(alerts):
    from apps.slack.blocks import alert_title

    rows = []
    for a in alerts:
        feed, note = _feed(a, a.latest_version)
        rows.append(
            {
                "alert": a,
                "title": alert_title(a, a.latest_version)
                if a.latest_version_id
                else a.event_type.name,
                "color": mapdata.alert_style(a)["color"],
                "on_map": a.geom is not None,
                "expires": a.ends_at or a.expires_at,
                "feed": feed,
                "feed_note": note,
            }
        )
    return rows


@require_GET
def alerts_panel(request):
    """Home page "Active alerts" panel (htmx partial)."""
    alerts = list(mapdata.active_alerts(viewer=request.user).select_related("latest_version"))
    return render(request, "core/_alerts.html", {"rows": _alert_rows(alerts)})


@never_cache
@require_GET
def my_alerts(request):
    """Home page "My Alerts" (owner request 2026-12-19): the active alerts at the signed-in
    person's position, or a note that it needs position tracking (htmx partial)."""
    from apps.whereabouts import mine

    if not request.user.is_authenticated:
        return HttpResponse(status=204)
    where = mine.my_position(request.user)
    context = {"where": where, "rows": [], "spc": [], "offices": []}
    if where:
        context["rows"] = _alert_rows(
            mine.alerts_at(where["lat"], where["lon"], viewer=request.user)
        )
        context["spc"] = mine.spc_at(where["lat"], where["lon"])
        context["offices"] = mine.office_outlooks_at(where["lat"], where["lon"])
    return render(request, "core/_my_alerts.html", context)


@never_cache
@require_GET
def my_notices(request):
    """Pop-up notices for the signed-in person (owner request 2026-12-19): new My Alerts
    and APRS messages received, each only if they chose it. ?since= the last check."""
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    from apps.whereabouts import mine

    user = request.user
    if not user.is_authenticated or not (user.toast_my_alerts or user.toast_aprs):
        return JsonResponse({"items": [], "off": True})
    now = timezone.now()
    since = parse_datetime(request.GET.get("since", "") or "")
    return JsonResponse({"now": now.isoformat(), "items": mine.notices(user, since, now)})


def _inside(alert, user):
    """Who and what is inside the alert now (owner request 2026-12-19); None if it can't
    be worked out (the pop-up still opens)."""
    from apps.whereabouts import inside

    if alert.status != alert.Status.ACTIVE:
        return None
    try:
        return inside.for_viewer(alert, user)
    except Exception:  # noqa: BLE001  the alert's text matters more
        logger.exception("Couldn't list who is inside alert %s", alert.pk)
        return None


@require_GET
def alert_detail(request, pk):
    """An NWS alert's full text and where each of its messages came from, as a fragment
    for the pop-up (Active alerts panel, map). NWS alerts are public."""
    from django.shortcuts import get_object_or_404

    from apps.alerts import testwarn
    from apps.alerts.ingest import find_twin
    from apps.alerts.models import Alert
    from apps.slack.blocks import _after_issue, alert_title

    alert = get_object_or_404(
        Alert.with_tests.select_related("event_type", "office", "latest_version"), pk=pk
    )
    if not testwarn.can_see(alert, request.user):
        raise Http404
    version = alert.latest_version
    feed, note = _feed(alert, version)
    messages = []
    for v in alert.versions.defer("raw").order_by("-sent_at", "-id"):
        lag = (v.received_at - v.sent_at).total_seconds() if v.sent_at else None
        twin = None
        if v.source == "api" and v.vtec:
            twin = find_twin(alert, v.vtec, v.sent_at, v.source)
        messages.append(
            {
                "v": v,
                "feed": "NWWS-OI" if v.source == "nwws" else "NWS API",
                "lag": None if lag is None else _after_issue(lag),
                "twin_first": twin is not None and twin.received_at <= v.received_at,
            }
        )
    product_text = (
        ((version.raw or {}).get("properties") or {}).get("nwwsText") if version else None
    )
    if not product_text:
        # The API copy replaced it: show the NWWS-OI product it was first posted from.
        nwws = alert.versions.filter(source="nwws").order_by("-sent_at").first()
        product_text = ((nwws.raw or {}).get("properties") or {}).get("nwwsText") if nwws else None
    return render(
        request,
        "core/_alert_detail.html",
        {
            "alert": alert,
            "version": version,
            "title": alert_title(alert, version) if version else alert.event_type.name,
            "color": mapdata.alert_style(alert)["color"],
            "feed": feed,
            "feed_note": note,
            "messages": messages,
            "inside": _inside(alert, request.user),
            "product_text": product_text,
        },
    )


@never_cache
@require_GET
def healthz(request):
    """Liveness/readiness check used by Docker healthchecks and the CI deploy job."""
    checks = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception:
        logger.exception("healthz: database check failed")
        checks["database"] = "error"
    try:
        redis.Redis.from_url(settings.REDIS_URL, socket_timeout=2).ping()
        checks["redis"] = "ok"
    except Exception:
        logger.exception("healthz: redis check failed")
        checks["redis"] = "error"

    if checks["database"] == "ok":
        try:
            missing = missing_partitions()
            checks["partitions"] = "ok" if not missing else "missing: " + ", ".join(missing)
        except Exception:
            logger.exception("healthz: partition check failed")
            checks["partitions"] = "error"

    healthy = all(v == "ok" for v in checks.values())
    return JsonResponse(
        {"status": "ok" if healthy else "error", "service": settings.SERVICE_ROLE, **checks},
        status=200 if healthy else 503,
    )


@require_GET
def favicon(request):
    """/favicon.ico, which browsers ask for on their own: the tornado icon."""
    from django.http import HttpResponseRedirect
    from django.templatetags.static import static

    response = HttpResponseRedirect(static("img/favicon.ico"))
    response["Cache-Control"] = "public, max-age=86400"
    return response


_MAP_NAME = re.compile(r"^[0-9a-f]{32}\.png$")


@require_GET
def relay_map(request, name):
    """Map images for webhook-mode Slack posts (Slack fetches them by URL)."""
    if not _MAP_NAME.match(name):
        raise Http404
    path = Path(settings.MEDIA_ROOT) / "relay-maps" / name
    if not path.is_file():
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/png")
    response["Cache-Control"] = "public, max-age=86400"
    return response


# --- Hazardous Weather Outlooks and Area Hydrologic Discussions (FR-121, FR-122) -------------


def _outlook_rows():
    from apps.alerts import outlooks

    return outlooks.current()


def outlooks_panel(request):
    """Home page "Outlooks" (htmx partial): each selected office's HWO and the flood
    discussions (AHD) that name it."""
    return render(request, "core/_outlooks.html", {"rows": _outlook_rows()})


@require_GET
def map_outlooks(request):
    """The map's Outlooks layer: one marker per selected office, at a point inside its area,
    with its outlook (graphical and/or text HWO) and AHDs."""
    out = []
    for row in _outlook_rows():
        office = row["office"]
        if office.boundary is None or not (row["ghwo"] or row["hwo"] or row["ahds"]):
            continue
        point = office.boundary.point_on_surface
        hwo, ghwo = row["hwo"], row["ghwo"]
        g = row["ghwo_summary"]
        out.append(
            {
                "office": office.code,
                "name": office.name,
                "lat": round(point.y, 4),
                "lon": round(point.x, 4),
                "url": reverse("outlook-office", args=[office.code]),
                "ghwo": (
                    {
                        "generated": mapdata._iso(ghwo.generated_at),
                        "top": g["top"],
                        "color": g["color"],
                        "notable": [
                            {"label": n[0], "hazard": n[1], "level": n[2], "definition": n[3]}
                            for n in g["notable"][:5]
                        ],
                    }
                    if ghwo
                    else None
                ),
                "hwo": (
                    {"issued": mapdata._iso(hwo.issued_at), **row["hwo_summary"]} if hwo else None
                ),
                "ahds": [
                    {
                        "url": reverse("outlook-detail", args=[a.pk]),
                        "issued": mapdata._iso(a.issued_at),
                        **summary,
                    }
                    for a, summary in row["ahds"]
                ],
            }
        )
    response = JsonResponse({"offices": out})
    response["Cache-Control"] = "max-age=60"
    return response


@require_GET
def outlook_office(request, code):
    """One office's outlook for the pop-up: the graphical HWO's 7-day table and risk map,
    its text HWO where it issues one, and AHDs naming it."""
    row = next((r for r in _outlook_rows() if r["office"].code == code.upper()), None)
    if row is None:
        raise Http404("Not a selected office")
    ghwo = row["ghwo"]
    pick = None
    if ghwo:
        # The map shown first: the highest risk in the next 3 periods, else today's severe.
        best = -1
        for hazard in ghwo.hazards:
            for day in hazard["days"][:3]:
                if (day.get("level") or 0) > best and day.get("image"):
                    best, pick = day.get("level") or 0, {"hazard": hazard["name"], **day}
    return render(request, "core/_outlook_office.html", {**row, "pick": pick})


@require_GET
def outlook_detail(request, pk):
    """An HWO's or AHD's whole text, as a fragment for the pop-up. Public NWS products."""
    from django.shortcuts import get_object_or_404

    from apps.alerts import outlooks
    from apps.alerts.models import TextProduct

    product = get_object_or_404(
        TextProduct.objects.select_related("office"), pk=pk, product_type__in=["HWO", "AHD"]
    )
    is_hwo = product.product_type == "HWO"
    return render(
        request,
        "core/_outlook_detail.html",
        {
            "product": product,
            "is_hwo": is_hwo,
            "summary": (outlooks.hwo_summary if is_hwo else outlooks.ahd_summary)(
                product.product_text
            ),
        },
    )


# --- Surface observations and river gauges (FR-58, FR-59) ------------------------------------


@require_GET
def map_obs(request):
    """The map's Observations layer: the latest from each ASOS/AWOS station in the CWAs.
    Loading it is what keeps the observations fetched (conditions.wanted)."""
    from apps.alerts import conditions

    out = [
        {
            "id": o.station,
            "name": o.name,
            "lat": round(o.location.y, 4),
            "lon": round(o.location.x, 4),
            "at": mapdata._iso(o.observed_at),
            "t": o.temp_f,
            "td": o.dewpoint_f,
            "dir": o.wind_dir,
            "kt": o.wind_kt,
            "gust": o.gust_kt,
            "vis": o.visibility_mi,
            "sky": o.sky,
            "wx": o.weather,
            "raw": o.raw,
        }
        for o in conditions.current_observations()
    ]
    pending = conditions.wanted("surface_obs")
    response = JsonResponse({"stations": out, "pending": pending})
    response["Cache-Control"] = "no-store" if pending else "max-age=60"
    return response


@require_GET
def map_gauges(request):
    """The map's River gauges layer: each gauge's latest stage and flood category. Loading it
    is what keeps the gauges fetched (conditions.wanted)."""
    from apps.alerts import conditions
    from apps.alerts.models import RiverGauge

    out = []
    for g in RiverGauge.objects.order_by("lid"):
        label, color, size = conditions.category(g.observed_category)
        f_label, f_color, f_size = conditions.category(g.forecast_category)
        out.append(
            {
                "id": g.lid,
                "name": g.name,
                "lat": round(g.location.y, 4),
                "lon": round(g.location.x, 4),
                "stage": g.observed_stage,
                "unit": g.stage_unit,
                "at": mapdata._iso(g.observed_at),
                "cat": g.observed_category,
                "label": label,
                "color": color,
                "size": max(size, f_size if g.forecast_category in conditions.FLOODING else 0),
                "fStage": g.forecast_stage,
                "fAt": mapdata._iso(g.forecast_at),
                "fCat": g.forecast_category,
                "fLabel": f_label,
                "fColor": f_color,
                "url": reverse("gauge-detail", args=[g.lid]),
            }
        )
    pending = conditions.wanted("river_gauges")
    response = JsonResponse({"gauges": out, "pending": pending})
    response["Cache-Control"] = "no-store" if pending else "max-age=60"
    return response


def _nwr_map():
    """The selected CWAs' counties as GeoJSON, each with the NOAA Weather Radio transmitters
    that broadcast for it, and those transmitters' sites."""
    from apps.alerts import nwr
    from apps.alerts.models import NwrCoverage, NwrTransmitter, Zone

    levels = [{"key": k, "label": v[0], "color": v[1]} for k, v in nwr.LEVELS.items()]
    if not NwrTransmitter.objects.exists():  # not fetched yet: don't paint every county grey
        return {"counties": {"type": "FeatureCollection", "features": []}, "transmitters": [],
                "levels": levels}  # fmt: skip
    codes = list(Office.objects.filter(is_selected=True).values_list("code", flat=True))
    counties = Zone.objects.filter(
        zone_type=Zone.ZoneType.COUNTY, cwa__in=codes, geom__isnull=False
    ).order_by("ugc")
    ugcs = [z.ugc for z in counties]
    listings = {}
    for c in (
        NwrCoverage.objects.filter(county__in=ugcs)
        .select_related("transmitter")
        .order_by("-transmitter__power_watts", "transmitter_id")
    ):
        listings.setdefault(c.county, []).append(c)
    rank = {"normal": 0, "degraded": 1, "out_of_service": 2}
    features, sites = [], {}
    for zone in counties:
        rows = sorted(
            listings.get(zone.ugc, []),
            key=lambda c: (rank.get(c.transmitter.status, 3), bool(c.part)),
        )
        level = nwr.level([(c.transmitter.status, c.part) for c in rows])
        label, color = nwr.LEVELS[level]
        name = (rows[0].county_name if rows else "") or zone.name or zone.ugc
        for c in rows:
            t = c.transmitter
            site = sites.setdefault(t.callsign, {"t": t, "counties": []})
            site["counties"].append(f"{name}, {zone.state}" + (f" ({c.part})" if c.part else ""))
        features.append(
            {
                "type": "Feature",
                "geometry": mapdata._geometry(zone.geom, mapdata.OUTLINE_SIMPLIFY_DEGREES),
                "properties": {
                    "ugc": zone.ugc,
                    "name": name,
                    "state": zone.state,
                    "level": level,
                    "label": label,
                    "color": color,
                    # The county's SAME code, for programming a weather radio: the whole
                    # county's (P = 0), whatever part a transmitter covers.
                    "same": f"0{rows[0].same_code[1:]}" if rows else "",
                    "transmitters": [
                        {
                            "callsign": c.transmitter.callsign,
                            "freq": f"{c.transmitter.frequency_mhz:.3f}",
                            "site": c.transmitter.site_name,
                            "where": c.transmitter.site_location,
                            "watts": c.transmitter.power_watts,
                            "status": c.transmitter.status,
                            "statusLabel": c.transmitter.get_status_display(),
                            "part": c.part,
                        }
                        for c in rows
                    ],
                },
            }
        )
    transmitters = [
        {
            "callsign": t.callsign,
            "freq": f"{t.frequency_mhz:.3f}",
            "site": t.site_name,
            "where": t.site_location,
            "state": t.state,
            "watts": t.power_watts,
            "status": t.status,
            "statusLabel": t.get_status_display(),
            "color": nwr.STATUS_COLORS.get(t.status, "#9ca3af"),
            "office": t.office,
            "lat": round(t.location.y, 4),
            "lon": round(t.location.x, 4),
            "counties": site["counties"],
        }
        for site in sites.values()
        if (t := site["t"]).location is not None
    ]
    return {
        "counties": {"type": "FeatureCollection", "features": features},
        "transmitters": sorted(transmitters, key=lambda t: t["callsign"]),
        "levels": levels,
    }


@require_GET
def map_nwr(request):
    """The map's NOAA Weather Radio layer (FR-54): the selected CWAs' counties coloured by
    their NWR coverage, and the transmitter sites. Loading it is what keeps the listing
    fetched (conditions.wanted)."""
    from apps.alerts import conditions, nwr
    from apps.alerts.models import NwrTransmitter

    from .cache import cached_json

    pending = conditions.wanted(nwr.FEED)
    latest = NwrTransmitter.objects.order_by("-fetched_at").values_list("fetched_at", flat=True)
    stamp = latest.first()
    offices = ",".join(Office.objects.filter(is_selected=True).order_by("code").values_list(
        "code", flat=True))  # fmt: skip
    key = f"map:nwr:{stamp.timestamp() if stamp else 0}:{offices}"
    data = cached_json(key, 3600, _nwr_map)
    response = JsonResponse({**data, "pending": pending})
    response["Cache-Control"] = "no-store" if pending else "max-age=300"
    return response


@require_GET
def gauge_detail(request, lid):
    """A river gauge for the pop-up: stage against its flood stages, and NWS's hydrograph."""
    from django.shortcuts import get_object_or_404

    from apps.alerts import conditions
    from apps.alerts.models import RiverGauge

    gauge = conditions.gauge_details(get_object_or_404(RiverGauge, lid=lid.upper()))
    stages = [
        (key, conditions.category(key)[0], conditions.category(key)[1], gauge.flood_stages[key])
        for key in reversed(conditions.FLOODING)
        if key in gauge.flood_stages
    ]
    return render(
        request,
        "core/_gauge_detail.html",
        {
            "gauge": gauge,
            "observed": conditions.category(gauge.observed_category),
            "forecast": conditions.category(gauge.forecast_category),
            "stages": stages,
            "hydrograph": conditions.hydrograph_url(gauge),
            "page": conditions.gauge_page_url(gauge),
        },
    )


# --- Map playback (FR-98 to FR-100) ---------------------------------------------------------

L2_ARCHIVE_KEY_RE = re.compile(r"^\d{4}/\d{2}/\d{2}/[A-Z]{4}/[A-Z]{4}\d{8}_\d{6}_V\d{2}$")


def _when(value):
    from django.utils.dateparse import parse_datetime

    when = parse_datetime((value or "").strip().replace(" ", "+"))
    if when is None or when.tzinfo is None:
        return None
    return when


@require_GET
def map_playback(request):
    """Radar frames, alerts in effect over time and storm reports for a past window, for the
    map's time slider. Signed in only (it reaches back through archives)."""
    from datetime import timedelta

    from django.core.cache import cache
    from django.utils import timezone

    from apps.reports.access import can_see_details
    from apps.reports.feed import ReportFilter

    from . import playback

    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to play back the map."}, status=403)
    cfg = playback.get()
    try:
        start, end = playback.window(
            _when(request.GET.get("start")), _when(request.GET.get("end")), cfg=cfg
        )
    except playback.PlaybackProblem as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    start, end = start.replace(second=0, microsecond=0), end.replace(second=0, microsecond=0)
    product = request.GET.get("product", "mosaic")
    site = request.GET.get("site", "")
    if site == "auto":  # the map's automatic radar: its first choice for this person
        from apps.alerts import auto_radar

        found = auto_radar.candidates(request.user)
        site = found[0].site if found else ""
    key = f"playback:{start:%Y%m%d%H%M}:{end:%Y%m%d%H%M}:{product}:{site}"
    shared = cache.get(key)
    if shared is None:
        shared = {
            **playback.alert_intervals(start, end),
            "radar": playback.radar_frames(product, site, start, end, cfg),
        }
        # A window that ended over an hour ago won't change; a recent one might.
        recent = end > timezone.now() - timedelta(hours=1)
        cache.set(key, shared, 60 if recent else 3600)
    data = {
        "start": playback._iso(start),
        "end": playback._iso(end),
        **shared,
        "reports": playback.reports(
            start,
            end,
            ReportFilter.from_query(request.GET),
            viewer=request.user if can_see_details(request.user) else None,
        ),
    }
    return JsonResponse(data)


@require_GET
def map_playback_l2(request):
    """Get one past Level II volume ready to draw (decoded once, then cached) for playback."""
    import httpx

    from apps.alerts import radar

    from . import playback

    if not request.user.is_authenticated:
        raise Http404
    site = radar.valid_site(request.GET.get("site"))
    key = request.GET.get("key", "")
    moment = request.GET.get("moment", "")
    if site is None or not L2_ARCHIVE_KEY_RE.match(key) or moment not in radar.L2_COLORMAPS:
        raise Http404
    try:
        ready = playback.prepare_l2(site, key, moment)
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Playback Level II %s unavailable: %s", key, exc)
        ready = False
    return JsonResponse({"ok": ready})
