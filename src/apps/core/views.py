import logging
import re
from pathlib import Path

import redis
from django.conf import settings
from django.db import connection
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.alerts.models import Office

from . import mapdata
from .partitions import missing_partitions

logger = logging.getLogger(__name__)


def home(request):
    config = {
        "dataUrl": reverse("map-data"),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "radarUrl": f"{settings.RADAR_TILE_BASE}/nexrad-n0q-900913/{{z}}/{{x}}/{{y}}.png",
        "radarOpacity": settings.RADAR_OPACITY,
        "center": list(_home_center()),
        "reportHours": list(mapdata.REPORT_HOURS),
        "defaultReportHours": mapdata.DEFAULT_REPORT_HOURS,
        "refreshSeconds": MAP_REFRESH_SECONDS,
    }
    from apps.reports import feed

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
    from apps.reports.feed import ReportFilter

    return JsonResponse(mapdata.map_payload(ReportFilter.from_query(request.GET)))


@require_GET
def alerts_panel(request):
    """Home page "Active alerts" panel (htmx partial)."""
    from apps.slack.blocks import alert_title

    alerts = list(mapdata.active_alerts().select_related("latest_version"))
    rows = [
        {
            "alert": a,
            "title": alert_title(a, a.latest_version) if a.latest_version_id else a.event_type.name,
            "color": mapdata.alert_style(a)["color"],
            "on_map": a.geom is not None,
            "expires": a.ends_at or a.expires_at,
        }
        for a in alerts
    ]
    return render(request, "core/_alerts.html", {"rows": rows})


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
