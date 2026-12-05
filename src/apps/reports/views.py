"""Spotter report page, submit endpoint, and lists (FR-3, 46, 116, 131, 132)."""

import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.alerts.models import Alert, Office

from .models import SpotterReport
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
    from apps.core import timezones

    from . import config as report_config
    from . import observations as O

    zone = report_config.user_time_zone(request.user)
    lat, lon = _map_center(alert)
    config = {
        "timeZone": zone,
        "alertId": alert.pk if alert else None,
        "testEvent": int(test_event) if test_of else None,
        "center": [lat, lon],
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "submitUrl": reverse("report-submit"),
        "homeUrl": reverse("home"),
        "userId": request.user.pk,
        "kinds": {
            k: {"category": c, "label": label, "needsText": needs}
            for k, (c, label, needs) in O.KINDS.items()
        },
        "rotationKinds": list(O.ROTATION_KINDS),
        "sources": {
            k: {"label": label, "required": req, "phone": phone}
            for k, (label, req, phone) in O.SOURCES.items()
        },
        "csrfCookie": settings.CSRF_COOKIE_NAME,
        "swUrl": reverse("report-sw"),
    }
    beaufort = [
        {"force": f, "name": n, "mph": f"{lo}–{hi}" if hi else f"{lo}+", "sign": sign}
        for f, (n, lo, hi, sign) in O.BEAUFORT.items()
    ]
    context = {
        "config": config,
        "alert_title": alert_title,
        "test_of": test_of,
        "zone_label": timezones.label(zone),
        "sources": [(k, v[0]) for k, v in O.SOURCES.items()],
        "kinds": {k: label for k, (_c, label, _n) in O.KINDS.items()},
        "hail_chart": O.HAIL_CHART,
        "beaufort_severe": [b for b in beaufort if b["force"] in O.BEAUFORT_SEVERE],
        "beaufort_nonsevere": [b for b in beaufort if b["force"] in O.BEAUFORT_NONSEVERE],
        "wind_devices": O.WIND_DEVICES,
        "flood_types": O.FLOOD_TYPES,
        "rain_periods": O.RAIN_PERIODS,
        "lightning_frequency": O.LIGHTNING_FREQUENCY,
        "outage_extent": O.OUTAGE_EXTENT,
        "road_causes": O.ROAD_CAUSES,
        "severe_mph": O.SEVERE_WIND_MPH,
    }
    return render(request, "reports/report.html", context)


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
        cleaned = clean_report(data, user=request.user)
    except Invalid as exc:
        # A resend of something already stored is fine even if, say, it's now >48 h old.
        existing = _existing(request.user, data.get("client_id"))
        if existing is not None:
            return JsonResponse(_payload(existing), status=200)
        return JsonResponse({"ok": False, "code": "invalid", "errors": exc.errors}, status=400)

    fields = cleaned["fields"]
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
            report = _create(user, cleaned)
            transaction.on_commit(lambda: _relay(report.pk))
    except IntegrityError:
        existing = _existing(user, fields["client_submission_id"])
        if existing is None:
            return JsonResponse(
                {"ok": False, "code": "conflict", "error": "Duplicate report id."}, status=409
            )
        return JsonResponse(_payload(existing), status=200)
    # Shown on the home page, where the report page goes once the report is in.
    from zoneinfo import ZoneInfo

    _code, _mag, title = headline_for(report)
    local = report.observed_at.astimezone(ZoneInfo(report.observed_tz or "UTC"))
    messages.success(
        request,
        f"{'TEST ' if report.is_test else ''}Report sent: {title.lower()} at "
        f"{local:%H:%M %Z}. Thank you!",
    )
    return JsonResponse(_payload(report), status=201)


def headline_for(report):
    from .observations import headline

    return headline(report.category, list(report.observations.all()))


def _create(user, cleaned):
    """Save a validated report with its observations (and casualties, kept apart)."""
    from .models import CasualtyReport, Observation
    from .observations import headline

    fields = dict(cleaned["fields"])
    observations = [Observation(**o) for o in cleaned["observations"]]
    code, magnitude, _title = headline(fields["category"], observations)
    report = SpotterReport.objects.create(
        submitted_by=user,
        reporter_name=user.get_full_name(),
        reporter_callsign=user.callsign or "",
        reporter_trained=user.is_trained_spotter,
        moderation_status=SpotterReport.Moderation.PUBLISHED,
        hazard_id=code,
        magnitude=magnitude,
        acknowledged_at=timezone.now(),
        created_by=user,
        modified_by=user,
        **fields,
    )
    for obs in observations:
        obs.report = report
    Observation.objects.bulk_create(observations)
    if cleaned["casualties"]:
        CasualtyReport.objects.create(report=report, **cleaned["casualties"])
    return report


def _existing(user, client_id):
    try:
        client_uuid = uuid.UUID(str(client_id))
    except ValueError:
        return None
    return SpotterReport.objects.filter(submitted_by=user, client_submission_id=client_uuid).first()


def _payload(report):
    return {"ok": True, "id": str(report.public_id), "client_id": str(report.client_submission_id)}


def _relay(report_id):
    """Geocode a typed location if needed, then post to Slack (tasks.after_submit)."""
    from .tasks import after_submit

    report = SpotterReport.objects.filter(pk=report_id).first()
    if report is not None:
        after_submit(report)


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
    from zoneinfo import ZoneInfo

    from .config import user_time_zone
    from .observations import CATEGORIES, SOURCE_SHORT, describe

    zone = user_time_zone(request.user)
    reports = (
        SpotterReport.objects.filter(submitted_by=request.user)
        .select_related("hazard", "alert")
        .prefetch_related("observations")
        .order_by("-observed_at")[:200]
    )
    rows = [
        {
            "report": r,
            # Formatted here: the template's date filter would convert back to UTC.
            "local": f"{r.observed_at.astimezone(ZoneInfo(zone)):%Y-%m-%d %H:%M %Z}",
            "category": CATEGORIES.get(r.category, ""),
            "lines": [describe(o) for o in r.observations.all()],
            "source": SOURCE_SHORT.get(r.source, r.source),
        }
        for r in reports
    ]
    return render(request, "reports/mine.html", {"rows": rows, "zone": zone})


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


@never_cache
@require_GET
def detail(request, public_id):
    """The whole report, as a fragment for the map's and net control's report popup.
    Approved users only; injuries / fatalities only for net control and public safety."""
    from django.http import HttpResponseForbidden

    from . import access
    from .feed import hazard_color
    from .observations import CATEGORIES, LOCATION_MODES, SOURCE_SHORT, describe

    if not access.can_see_details(request.user):
        return HttpResponseForbidden("Sign in with an approved account to see report details.")
    report = get_object_or_404(
        SpotterReport.objects.select_related(
            "hazard", "submitted_by", "alert__event_type"
        ).prefetch_related("observations"),
        public_id=public_id,
        moderation_status__in=["published", "approved"],
    )
    privileged = access.can_see_casualties(request.user)
    if report.rejected_at and not privileged:
        from django.http import Http404

        raise Http404("No such report.")
    from apps.slack.relay import _relayed

    relayed = _relayed(report)
    casualties = None
    if privileged:
        from .models import CasualtyReport

        casualties = CasualtyReport.objects.filter(report=report).first()
    entered = ""
    if report.observed_tz:
        from zoneinfo import ZoneInfo

        try:
            local = report.observed_at.astimezone(ZoneInfo(report.observed_tz))
            entered = f"{local:%Y-%m-%d %H:%M %Z}"
        except (KeyError, ValueError):
            entered = ""
    return render(
        request,
        "reports/_detail.html",
        {
            "r": report,
            "who": access.reporter(report, privileged=privileged),
            "color": hazard_color(report.hazard.code),
            "lines": [describe(o) for o in report.observations.all()],
            "category": CATEGORIES.get(report.category, ""),
            "source": SOURCE_SHORT.get(report.source, report.source),
            "location_mode": LOCATION_MODES.get(report.location_mode, report.location_mode),
            "entered": entered,
            "privileged": privileged,
            "casualties": casualties,
            "relayed": relayed,
        },
    )


def _log_access(request):
    from . import access

    if not request.user.is_authenticated:
        return redirect(f"{settings.LOGIN_URL}?next={request.get_full_path()}")
    if not access.can_see_casualties(request.user):
        from django.http import HttpResponseForbidden

        return HttpResponseForbidden(
            "The report log is for net control, public safety / EMA / NWS staff and administrators."
        )
    return None


def report_log(request):
    """Every spotter report in a date range with dispositions, contacts and injuries /
    fatalities, for public safety, net control and administrators (FR-81)."""
    from . import log
    from .config import user_time_zone
    from .models import HazardType

    denied = _log_access(request)
    if denied:
        return denied
    zone = user_time_zone(request.user)
    f = log.LogFilter.from_query(request.GET, zone)
    qs = log.reports(f)
    total = qs.count()
    rows = [log.row(r, zone) for r in qs[: log.PAGE_ROWS]]
    return render(
        request,
        "reports/log.html",
        {
            "f": f,
            "rows": rows,
            "total": total,
            "limited": total > len(rows),
            "statuses": list(log.STATUSES.items()),
            "hazards": HazardType.objects.filter(is_active=True).order_by("sort_order", "label"),
            "qs": f.querystring(),
            "zone": zone,
        },
    )


def report_log_export(request, fmt):
    from . import log
    from .config import user_time_zone

    denied = _log_access(request)
    if denied:
        return denied
    zone = user_time_zone(request.user)
    f = log.LogFilter.from_query(request.GET, zone)
    rows = [log.row(r, zone) for r in log.reports(f).iterator(chunk_size=500)]
    name = f"storm-reports-{f.start_date:%Y%m%d}-{f.end_date:%Y%m%d}"
    if fmt == "csv":
        response = HttpResponse(log.to_csv(rows), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    else:
        response = HttpResponse(
            json.dumps(log.to_geojson(rows)), content_type="application/geo+json"
        )
        response["Content-Disposition"] = f'attachment; filename="{name}.geojson"'
    response["Cache-Control"] = "no-store"
    return response


def lsr_detail(request, pk):
    """An NWS Local Storm Report with its whole LSR product text, as a fragment for the
    map's report popup. LSRs are public NWS products, so anyone can see them."""
    from apps.alerts.lsr import split_at_report
    from apps.alerts.models import LocalStormReport

    from .feed import OTHER, OTHER_COLOR, hazard_color, lsr_hazard

    lsr = get_object_or_404(
        LocalStormReport.objects.select_related("text_product", "office"), pk=pk
    )
    product = lsr.text_product
    before, block, after = split_at_report(product.product_text, lsr.location, lsr.event_type)
    code = lsr_hazard(lsr.event_type)
    qualifier = {"E": "estimated", "M": "measured", "U": ""}.get(lsr.magnitude_qualifier, "")
    magnitude = ""
    if lsr.magnitude is not None:
        magnitude = f"{lsr.magnitude.normalize():f} {lsr.magnitude_units}".strip()
    return render(
        request,
        "reports/_lsr_detail.html",
        {
            "lsr": lsr,
            "product": product,
            "color": hazard_color(code) if code != OTHER else OTHER_COLOR,
            "magnitude": magnitude,
            "qualifier": qualifier,
            "before": before,
            "block": block,
            "after": after,
        },
    )
