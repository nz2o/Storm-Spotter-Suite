import logging

import redis
from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .partitions import missing_partitions

logger = logging.getLogger(__name__)


def home(request):
    return render(request, "core/home.html")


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
