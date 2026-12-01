"""Spotter report page, submit endpoint, and lists (FR-3, 46, 116, 131, 132)."""

import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.alerts.models import Alert, Office

from .models import HazardType, SpotterReport
from .validation import Invalid, clean_report, test_title

RATE_LIMIT_PER_HOUR = 30
DEFAULT_CENTER = (33.5, -86.8)  # used only when no CWA is selected


def _blocker(user):
    """Why this user can't report yet: (code, message) or None."""
    if not user.is_authenticated:
        return "signin", "Sign in to send a report."
    if not user.is_approved:
        return "pending", "Your account is waiting for an administrator's approval."
    missing = user.missing_profile_items()
    if missing:
        return "profile", "Before sending reports, add " + ", ".join(missing) + " to your profile."
    return None


def _map_center(alert):
    geom = alert.geom if alert is not None and alert.geom else None
    if geom is None:
        office = Office.objects.filter(is_primary=True).exclude(boundary__isnull=True).first()
        geom = office.boundary if office else None
    if geom is None:
        return DEFAULT_CENTER
    c = geom.centroid
    return (c.y, c.x)


@never_cache
def report_page(request):
    blocker = _blocker(request.user)
    if blocker:
        code, text = blocker
        if code == "signin":
            return redirect(f"{reverse('account_login')}?next={request.get_full_path()}")
        if code == "pending":
            return redirect("account_pending")
        messages.warning(request, text)
        return redirect(f"{reverse('account_profile')}?next={request.get_full_path()}")
    alert = None
    if request.GET.get("alert", "").isdigit():
        alert = (
            Alert.objects.select_related("event_type", "latest_version")
            .filter(pk=int(request.GET["alert"]))
            .first()
        )
    alert_title = test_of = None
    test_event = request.GET.get("test", "")
    if test_event.isdigit():
        alert = None
        test_of = test_title(test_event)
    elif alert is not None and alert.latest_version_id:
        from apps.slack.blocks import alert_title as title_for

        alert_title = title_for(alert, alert.latest_version)
        if alert.warning_id:
            alert_title += f" · {alert.warning_id}"
    hazards = [
        {
            "code": h.code,
            "label": h.label,
            "magnitude_label": h.magnitude_label,
            "magnitude_unit": h.magnitude_unit,
        }
        for h in HazardType.objects.filter(is_active=True)
    ]
    lat, lon = _map_center(alert)
    config = {
        "hazards": hazards,
        "alertId": alert.pk if alert else None,
        "testEvent": int(test_event) if test_of else None,
        "center": [lat, lon],
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "submitUrl": reverse("report-submit"),
        "homeUrl": reverse("home"),
        "callsign": request.user.callsign or "",
        "userId": request.user.pk,
        "csrfCookie": settings.CSRF_COOKIE_NAME,
        "swUrl": reverse("report-sw"),
    }
    return render(
        request,
        "reports/report.html",
        {"config": config, "alert_title": alert_title, "test_of": test_of, "hazards": hazards},
    )


@require_POST
def submit(request):
    """JSON in, JSON out. Idempotent on the client's report id, so the page can resend
    a report it isn't sure arrived (FR-132)."""
    blocker = _blocker(request.user)
    if blocker:
        code, text = blocker
        return JsonResponse({"ok": False, "code": code, "error": text}, status=403)
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse(
            {"ok": False, "code": "invalid", "errors": {"__all__": "Bad data."}}, status=400
        )
    try:
        fields = clean_report(data)
    except Invalid as exc:
        # A resend of something already stored is fine even if, say, it's now >48 h old.
        existing = _existing(request.user, data.get("client_id"))
        if existing is not None:
            return JsonResponse(_payload(existing), status=200)
        return JsonResponse({"ok": False, "code": "invalid", "errors": exc.errors}, status=400)

    existing = _existing(request.user, fields["client_submission_id"])
    if existing is not None:
        return JsonResponse(_payload(existing), status=200)

    hour_ago = timezone.now() - timedelta(hours=1)
    if SpotterReport.objects.filter(
        submitted_by=request.user, created_at__gte=hour_ago
    ).count() >= (RATE_LIMIT_PER_HOUR):
        return JsonResponse(
            {
                "ok": False,
                "code": "rate",
                "error": "Too many reports in the last hour; this one will be retried.",
            },
            status=429,
        )

    user = request.user
    try:
        with transaction.atomic():
            report = SpotterReport.objects.create(
                submitted_by=user,
                reporter_name=user.get_full_name(),
                reporter_trained=user.is_trained_spotter,
                moderation_status=SpotterReport.Moderation.PUBLISHED,
                created_by=user,
                modified_by=user,
                **fields,
            )
            transaction.on_commit(lambda: _relay(report.pk))
    except IntegrityError:
        existing = _existing(user, fields["client_submission_id"])
        if existing is None:
            return JsonResponse(
                {"ok": False, "code": "conflict", "error": "Duplicate report id."}, status=409
            )
        return JsonResponse(_payload(existing), status=200)
    # Shown on the home page, where the report page goes once the report is in.
    what = report.hazard.label.lower()
    if report.magnitude is not None:
        what += f" {report.magnitude.normalize():f} {report.hazard.magnitude_unit}".rstrip()
    messages.success(
        request,
        f"{'TEST ' if report.is_test else ''}Report sent: {what} at "
        f"{report.observed_at:%H:%M}Z. Thank you!",
    )
    return JsonResponse(_payload(report), status=201)


def _existing(user, client_id):
    try:
        client_uuid = uuid.UUID(str(client_id))
    except ValueError:
        return None
    return SpotterReport.objects.filter(submitted_by=user, client_submission_id=client_uuid).first()


def _payload(report):
    return {"ok": True, "id": str(report.public_id), "client_id": str(report.client_submission_id)}


def _relay(report_id):
    from apps.slack.tasks import relay_spotter_report

    relay_spotter_report.delay(report_id)


@require_GET
def recent(request):
    """Home page "Recent reports" panel (htmx partial): spotter reports and NWS LSRs,
    filtered like the map."""
    from .feed import ReportFilter, items

    report_filter = ReportFilter.from_query(request.GET)
    return render(
        request,
        "reports/_recent.html",
        {"items": items(report_filter, limit=50), "filter": report_filter},
    )


@login_required
def mine(request):
    reports = (
        SpotterReport.objects.filter(submitted_by=request.user)
        .select_related("hazard", "alert")
        .order_by("-observed_at")[:200]
    )
    return render(request, "reports/mine.html", {"reports": reports})


def service_worker(request):
    """Served from /report/ so its scope covers the report page (FR-132 offline open)."""
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static

    path = finders.find("js/report-sw.js")
    body = open(path, encoding="utf-8").read() if path else ""
    assets = [
        reverse("report"),
        static("css/app.css"),
        static("js/report.js"),
        static("vendor/leaflet/leaflet.js"),
        static("vendor/leaflet/leaflet.css"),
        static("vendor/leaflet/images/marker-icon.png"),
        static("vendor/leaflet/images/marker-icon-2x.png"),
        static("vendor/leaflet/images/marker-shadow.png"),
        static("vendor/htmx.min.js"),
    ]
    body = body.replace("__ASSETS__", json.dumps(assets))
    response = HttpResponse(body, content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    return response
