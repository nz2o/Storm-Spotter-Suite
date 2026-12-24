"""Spotter report page, submit endpoint, and lists (FR-3, 46, 116, 131, 132)."""

import json
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.sharing import Viewer
from apps.alerts.models import Alert, Office
from apps.core import limits

from . import config as report_config
from .models import SpotterReport
from .validation import Invalid, clean_report, test_title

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
    return _render_form(request, alert, request.GET.get("test", ""))


def _render_form(request, alert, test_event, edit=None):
    """The report form: new, or (edit = {...}) a sender's edit of their report (FR-66)."""
    alert_title = test_of = None
    if test_event.isdigit():
        alert = None
        test_of = test_title(test_event)
    elif alert is not None and alert.latest_version_id:
        from apps.slack.blocks import alert_title as title_for

        alert_title = title_for(alert, alert.latest_version)
        if alert.warning_id:
            alert_title += f" · {alert.warning_id}"
    from apps.core import timezones

    from . import observations as O
    from . import photo_config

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
        "locateUrl": reverse("report-locate"),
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
        "photos": photo_config.client_settings(),
        "csrfCookie": settings.CSRF_COOKIE_NAME,
        "swUrl": reverse("report-sw"),
        # Leaflet guesses its pin images' folder from its CSS, which fails with hashed
        # static files (the pin was a broken image): give it the real URLs.
        "markerIcon": {
            "iconUrl": static("vendor/leaflet/images/marker-icon.png"),
            "iconRetinaUrl": static("vendor/leaflet/images/marker-icon-2x.png"),
            "shadowUrl": static("vendor/leaflet/images/marker-shadow.png"),
        },
    }
    if edit:
        config["edit"] = edit
        config["swUrl"] = None
    beaufort = [
        {"force": f, "name": n, "mph": f"{lo}–{hi}" if hi else f"{lo}+", "sign": sign}
        for f, (n, lo, hi, sign) in O.BEAUFORT.items()
    ]
    context = {
        "config": config,
        "edit": edit,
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
        "photo_statuses": list(O.PHOTO_STATUSES.items()),
        "photo_cfg": photo_config.get(),
    }
    return render(request, "reports/report.html", context)


def _locate_allowed(user):
    """At most Config → Reports' look-ups a minute per person (shared across workers)."""
    import redis
    from django.conf import settings

    from . import config

    try:
        client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=2)
        key = f"sss:report-locate:{user.pk}:{int(timezone.now().timestamp() // 60)}"
        count = client.incr(key)
        client.expire(key, 90)
        return count <= config.get()["lookups_per_minute"]
    except redis.RedisError:
        return True


@require_GET
def report_icon(request, pk):
    """An uploaded report-type map icon (Config → Report icons). Public, like the map; the
    URL carries the picture's hash, so it can be cached for a long time."""
    from django.http import Http404

    from .models import ReportIcon

    data = ReportIcon.objects.filter(pk=pk).values_list("image", flat=True).first()
    if not data:
        raise Http404
    response = HttpResponse(bytes(data), content_type="image/png")
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_GET
def locate(request):
    """Look up a typed report location before it's sent (FR-115): the form shows the pin
    so the reporter can confirm or move it. Same geocoders and place cache as after
    sending. {"found": true, "lat", "lon"}, or {"found": false} (and "off" when no geocoder
    is set up)."""
    from types import SimpleNamespace

    from . import config, geocode

    blocker = _blocker(request.user)
    if blocker:
        return JsonResponse({"found": False, "error": blocker[1]}, status=403)
    g = request.GET
    mode = g.get("mode")
    city, state = g.get("city", "").strip()[:80], g.get("state", "").strip().upper()
    place = SimpleNamespace(
        location_mode=mode,
        location_street1=g.get("street1", "").strip()[:100],
        location_street2=g.get("street2", "").strip()[:100],
        location_landmark=g.get("landmark", "").strip()[:150],
        location_city=city,
        location_state=state,
    )
    filled = (
        place.location_street1 and place.location_street2
        if mode == "cross_streets"
        else place.location_landmark
        if mode == "landmark"
        else False
    )
    if not (filled and city and len(state) == 2 and state.isalpha()):
        return JsonResponse(
            {"found": False, "error": "Fill in the place, city and state."}, status=400
        )
    if not config.geocoders():
        return JsonResponse({"found": False, "off": True})
    if not _locate_allowed(request.user):
        limits.site_hit("report_locate", request.user)
        return JsonResponse(
            {"found": False, "error": "Too many look-ups; wait a minute."}, status=429
        )
    found = geocode.lookup(geocode.queries(place))
    response = JsonResponse(
        {"found": True, "lat": round(found[0], 6), "lon": round(found[1], 6)}
        if found
        else {"found": False}
    )
    response["Cache-Control"] = "private, max-age=300"
    return response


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
    if (
        SpotterReport.objects.filter(submitted_by=request.user, created_at__gte=hour_ago).count()
        >= report_config.get()["reports_per_hour"]
    ):
        limits.site_hit("report_submit", request.user)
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
    photo_input = cleaned.get("photos") or {"links": [], "files": 0, "remove": []}
    if fields.get("photo_status") == "attached" and not (
        photo_input["links"] or photo_input["files"]
    ):
        fields["photo_status"] = ""  # "attached", but nothing is coming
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
    if photo_input["links"]:
        from . import photos

        photos.set_links(report, photo_input["links"], user)
    return report


def _existing(user, client_id):
    try:
        client_uuid = uuid.UUID(str(client_id))
    except ValueError:
        return None
    return SpotterReport.objects.filter(submitted_by=user, client_submission_id=client_uuid).first()


def _payload(report):
    return {
        "ok": True,
        "id": str(report.public_id),
        "client_id": str(report.client_submission_id),
        # Where the device sends the photos it queued with this report (FR-56).
        "photos_url": reverse("report-photo-upload", args=[report.public_id]),
    }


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
    from apps.uls.verify import prime

    from .feed import ReportFilter, items

    report_filter = ReportFilter.from_query(request.GET)
    rows = items(report_filter, limit=50)
    prime([r.get("callsign") for r in rows if r.get("callsign")])  # FCC marks, one lookup
    return render(request, "reports/_recent.html", {"items": rows, "filter": report_filter})


@login_required
def mine(request):
    from zoneinfo import ZoneInfo

    from . import editing
    from .config import user_time_zone
    from .observations import CATEGORIES, SOURCE_SHORT, describe

    zone = user_time_zone(request.user)
    tz = ZoneInfo(zone)
    reports = (
        SpotterReport.objects.filter(submitted_by=request.user)
        .select_related("hazard", "alert")
        .prefetch_related("observations", "edits")
        .order_by("-observed_at")[:200]
    )
    now = timezone.now()

    def edit_info(r):
        status = editing.edit_status(r, request.user, now)
        edits = sorted(r.edits.all(), key=lambda e: e.edited_at)
        return {
            "can_edit": status.ok,
            "edit_until": f"{status.until.astimezone(tz):%H:%M %Z}" if status.ok else "",
            "edits": len(edits),
            "last_edit": f"{edits[-1].edited_at.astimezone(tz):%Y-%m-%d %H:%M %Z}" if edits else "",
        }

    rows = [
        {
            **edit_info(r),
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
    body = Path(path).read_text(encoding="utf-8") if path else ""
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
    from . import editing, moderation
    from .models import ContentFlag

    privileged = access.can_see_casualties(request.user)
    viewer = Viewer(request.user)
    phones_ok = viewer.report_phones(report)
    moderator = moderation.can_moderate(request.user)
    if report.rejected_at and not (privileged or moderator):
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
            "who": access.reporter(report, privileged=phones_ok, viewer=viewer),
            "phones_ok": phones_ok,
            "color": hazard_color(report.hazard.code),
            "lines": [describe(o) for o in report.observations.all()],
            "category": CATEGORIES.get(report.category, ""),
            "source": SOURCE_SHORT.get(report.source, report.source),
            "location_mode": LOCATION_MODES.get(report.location_mode, report.location_mode),
            "entered": entered,
            "privileged": privileged,
            "casualties": casualties,
            "relayed": relayed,
            "edit": editing.edit_status(report, request.user),
            "edits": list(report.edits.order_by("-edited_at")[:20]),
            "can_flag": moderation.can_flag(request.user, report),
            "flag_reasons": ContentFlag.Reason.choices,
            "moderator": moderator,
            "flags": (
                list(report.flags.filter(outcome="").select_related("flagged_by"))
                if moderator
                else []
            ),
            "hidden_by_moderation": moderation.hidden_by_moderation(report),
            "can_delete": moderation.can_delete(request.user),
            "next": request.GET.get("next", ""),
            **_photo_context(report, request.user, privileged or moderator),
        },
    )


def _photo_context(report, user, sees_hidden, share=None):
    from . import photos
    from .observations import PHOTO_STATUSES

    rows = photos.photos_for(report, None if share else user, share=bool(share))
    if share:

        def url(p, variant):
            return reverse("share-photo", args=[share, p.pk, variant])

    else:

        def url(p, variant):
            return reverse("report-photo", args=[p.pk, variant])

    items = [
        {
            "p": p,
            "full": url(p, "full") if p.file_name else "",
            "thumb": url(p, "thumb") if p.file_name else "",
            "original": (
                url(p, "original") if p.original_name and sees_hidden and not share else ""
            ),
        }
        for p in rows
    ]
    context = {
        "photo_items": items,
        "photo_status": PHOTO_STATUSES.get(report.photo_status, ""),
        "show_photo_meta": sees_hidden and not share,
    }
    if not share:
        context.update(
            can_share=photos.can_share(user, report),
            can_revoke_shares=photos.can_revoke(user, report),
            live_shares=photos.live_links(report).count(),
        )
    return context


def _log_access(request):
    from . import access

    if not request.user.is_authenticated:
        return redirect(f"{settings.LOGIN_URL}?next={request.get_full_path()}")
    if not access.can_see_log(request.user):
        from django.http import HttpResponseForbidden

        return HttpResponseForbidden(
            "The report log is for net control, public safety / EMA / NWS staff, moderators "
            "and administrators."
        )
    return None


def report_log(request):
    """Every spotter report in a date range with dispositions, contacts and injuries /
    fatalities, for public safety, net control and administrators (FR-81), and moderators
    without the injuries / fatalities."""
    from . import access, log
    from .config import user_time_zone
    from .models import HazardType

    denied = _log_access(request)
    if denied:
        return denied
    zone = user_time_zone(request.user)
    f = log.LogFilter.from_query(request.GET, zone)
    qs = log.reports(f)
    total = qs.count()
    viewer = Viewer(request.user)
    cas = access.can_see_casualties(request.user)  # moderators: the log without them
    rows = [log.row(r, zone, viewer, cas) for r in qs[: log.PAGE_ROWS]]
    from apps.uls.verify import prime

    prime([r["callsign"] for r in rows if r["callsign"]])  # FCC marks, one lookup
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
            "casualties_ok": cas,
        },
    )


def report_log_export(request, fmt):
    from . import access, log
    from .config import user_time_zone

    denied = _log_access(request)
    if denied:
        return denied
    zone = user_time_zone(request.user)
    f = log.LogFilter.from_query(request.GET, zone)
    viewer = Viewer(request.user)
    cas = access.can_see_casualties(request.user)
    rows = [log.row(r, zone, viewer, cas) for r in log.reports(f).iterator(chunk_size=500)]
    name = f"storm-reports-{f.start_date:%Y%m%d}-{f.end_date:%Y%m%d}"
    if fmt == "csv":
        response = HttpResponse(log.to_csv(rows, cas), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    else:
        response = HttpResponse(
            json.dumps(log.to_geojson(rows, cas)), content_type="application/geo+json"
        )
        response["Content-Disposition"] = f'attachment; filename="{name}.geojson"'
    response["Cache-Control"] = "no-store"
    return response


def _own_report(request, public_id):
    return get_object_or_404(
        SpotterReport.objects.select_related("alert", "hazard"),
        public_id=public_id,
        submitted_by=request.user,
    )


@never_cache
@login_required
def edit_page(request, public_id):
    """The report form filled in with the sender's report, to correct it (FR-66)."""
    from zoneinfo import ZoneInfo

    from . import editing
    from .config import user_time_zone

    report = _own_report(request, public_id)
    status = editing.edit_status(report, request.user)
    if not status.ok:
        messages.warning(request, status.why)
        return redirect("reports-mine")
    until = status.until.astimezone(ZoneInfo(user_time_zone(request.user)))
    edit = {
        "saveUrl": reverse("report-edit-save", args=[report.public_id]),
        "doneUrl": reverse("reports-mine"),
        "item": editing.item_for(report),
        "number": report.pk,
        "until": f"{until:%H:%M %Z}",
        "testOf": report.test_of if report.is_test else "",
        "photos": [
            {
                "id": p.pk,
                "thumb": reverse("report-photo", args=[p.pk, "thumb"]) if p.file_name else "",
                "hidden": bool(p.hidden_at),
            }
            for p in report.photos.filter(kind="upload")
        ],
    }
    return _render_form(request, report.alert, "", edit=edit)


@require_POST
@login_required
def edit_save(request, public_id):
    """JSON in, JSON out, like submit; not queued offline (an edit needs the server)."""
    from . import editing

    report = _own_report(request, public_id)
    files = []
    try:
        if request.content_type == "multipart/form-data":  # with photos added (FR-56)
            data = json.loads(request.POST.get("data") or "{}")
            files = request.FILES.getlist("photo")
            metas = json.loads(request.POST.get("photo_meta") or "[]")
            if isinstance(metas, list):
                for upload, meta in zip(files, metas, strict=False):
                    upload.photo_meta = meta
        else:
            data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"ok": False, "errors": {"__all__": "Bad data."}}, status=400)
    try:
        edit = editing.apply_edit(report, request.user, data, files=files)
    except Invalid as exc:
        return JsonResponse({"ok": False, "code": "invalid", "errors": exc.errors}, status=400)
    except PermissionError as exc:
        return JsonResponse({"ok": False, "code": "locked", "error": str(exc)}, status=403)
    if edit is None:
        messages.info(request, f"Report #{report.pk}: nothing changed.")
    else:
        messages.success(request, f"Report #{report.pk} updated.")
    return JsonResponse({"ok": True, "changed": edit is not None, "next": reverse("reports-mine")})


def _back(request, fallback="home"):
    from django.utils.http import url_has_allowed_host_and_scheme

    target = request.POST.get("next") or request.META.get("HTTP_REFERER") or ""
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect(fallback)


@require_POST
@login_required
def flag_report(request, public_id):
    """Anyone approved flags someone else's report for a Code of Conduct problem (FR-106)."""
    from . import moderation

    report = get_object_or_404(SpotterReport, public_id=public_id)
    try:
        moderation.flag(
            report, request.user, request.POST.get("reason", ""), request.POST.get("note", "")
        )
    except moderation.ModerationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Thanks: report #{report.pk} was sent to the moderators.")
    return _back(request)


def _moderator_or_403(request):
    from django.http import HttpResponseForbidden

    from . import moderation

    if not request.user.is_authenticated:
        return redirect(f"{settings.LOGIN_URL}?next={request.get_full_path()}")
    if not moderation.can_moderate(request.user):
        return HttpResponseForbidden("Moderators only.")
    return None


@never_cache
def moderation_page(request):
    """Open Code of Conduct flags, and reports moderation has hidden (FR-107)."""
    from collections import OrderedDict

    from . import moderation
    from .models import ContentFlag

    denied = _moderator_or_403(request)
    if denied:
        return denied
    flags = (
        ContentFlag.objects.filter(outcome="")
        .select_related("report__hazard", "flagged_by", "report__submitted_by")
        .prefetch_related("report__photos")
        .order_by("-flagged_at")
    )
    grouped = OrderedDict()
    for f in flags:
        grouped.setdefault(f.report_id, {"report": f.report, "flags": []})["flags"].append(f)
    hidden = (
        SpotterReport.objects.filter(rejected_reason__startswith=moderation.HIDDEN_PREFIX)
        .exclude(rejected_at__isnull=True)
        .select_related("hazard", "rejected_by")
        .order_by("-rejected_at")[:50]
    )
    decided = (
        ContentFlag.objects.exclude(outcome="")
        .select_related("report", "decided_by")
        .order_by("-decided_at")[:20]
    )
    from apps.accounts import suspension as susp

    suspensions = list(susp.open_suspensions()[:100])
    for s in suspensions:
        s.can_lift = susp.why_not_lift(request.user, s) is None
    return render(
        request,
        "reports/moderation.html",
        {
            "suspensions": suspensions,
            "groups": list(grouped.values()),
            "hidden": hidden,
            "decided": decided,
            "reasons": ContentFlag.Reason.choices,
        },
    )


@require_POST
def moderate(request, public_id, action):
    """Hide / unhide / dismiss flags (moderators), delete (administrators). From the
    moderation page (redirects back) or the report popup (answers JSON when asked)."""
    from django.http import Http404, JsonResponse

    from . import moderation

    denied = _moderator_or_403(request)
    if denied:
        return denied
    report = get_object_or_404(SpotterReport, public_id=public_id)
    wants_json = "application/json" in request.headers.get("Accept", "")
    done = ""
    try:
        if action == "hide":
            moderation.hide(
                report, request.user, request.POST.get("reason", ""), request.POST.get("note", "")
            )
            done = f"Report #{report.pk} hidden."
        elif action == "unhide":
            moderation.unhide(report, request.user)
            done = f"Report #{report.pk} is visible again."
        elif action == "dismiss":
            moderation.dismiss(report, request.user, request.POST.get("note", ""))
            done = f"Flags on report #{report.pk} dismissed."
        elif action == "delete":
            number = report.pk
            moderation.delete(report, request.user)
            done = f"Report #{number} deleted."
        else:
            raise Http404
    except moderation.ModerationError as exc:
        if wants_json:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return _back(request, "moderation")
    if wants_json:
        return JsonResponse({"ok": True, "message": done, "deleted": action == "delete"})
    messages.success(request, done)
    return _back(request, "moderation")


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


# --- photos (FR-56, FR-105) ---------------------------------------------------------------------
@require_POST
def photo_upload(request, public_id):
    """One photo from the sender's device, after its report arrived (multipart: photo, key)."""
    from . import photos

    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Sign in again to send photos."}, status=403)
    report = get_object_or_404(SpotterReport, public_id=public_id, submitted_by=request.user)
    upload = request.FILES.get("photo")
    if upload is None:
        return JsonResponse({"ok": False, "error": "No photo in the upload."}, status=400)
    try:
        try:
            meta = json.loads(request.POST.get("meta") or "null")
        except ValueError:
            meta = None
        photo = photos.add_upload(
            report, request.user, upload, request.POST.get("key", ""), meta=meta
        )
    except PermissionError as exc:
        return JsonResponse({"ok": False, "code": "closed", "error": str(exc)}, status=403)
    except photos.PhotoError as exc:
        return JsonResponse({"ok": False, "code": "invalid", "error": str(exc)}, status=400)
    if request.POST.get("last", "1") == "1":
        photos.photos_arrived(report.pk)
    return JsonResponse({"ok": True, "id": photo.pk}, status=201)


@never_cache
@require_GET
def photo_file(request, pk, variant):
    """A photo, its thumbnail or (net control, public safety, moderators) the file as sent.
    Approved, signed-in users only (FR-105); share links use share_photo."""
    from django.http import Http404, HttpResponseForbidden

    from . import access, photos
    from .models import ReportPhoto

    if not access.can_see_details(request.user):
        return HttpResponseForbidden("Sign in with an approved account to see photos.")
    photo = get_object_or_404(ReportPhoto.objects.select_related("report"), pk=pk)
    if not photos.can_view(request.user, photo):
        raise Http404("No such photo.")
    if variant == "original" and not photos.sees_hidden(request.user):
        raise Http404("No such photo.")
    return photos.serve(photo, variant)


@require_POST
def photo_moderate(request, pk, action):
    """A moderator hides one photo (or puts it back), leaving the rest of the report."""
    from . import photos
    from .models import ReportPhoto

    denied = _moderator_or_403(request)
    if denied:
        return denied
    photo = get_object_or_404(ReportPhoto.objects.select_related("report"), pk=pk)
    if action == "hide":
        photos.hide(photo, request.user, request.POST.get("reason", ""))
        messages.success(request, f"Photo hidden on report #{photo.report_id}.")
    elif action == "unhide":
        photos.unhide(photo, request.user)
        messages.success(request, f"Photo visible again on report #{photo.report_id}.")
    else:
        from django.http import Http404

        raise Http404
    return _back(request, "moderation")


@never_cache
@require_GET
def slack_photo(request, token):
    """Webhook mode: the photo Slack shows in a report post, from a signed, unlisted link.
    Stops working once the photo is hidden or the report removed."""
    from django.http import Http404

    from . import photos

    photo = photos.photo_for_slack_token(token)
    if photo is None:
        raise Http404("No such photo.")
    response = photos.serve(photo, "full")
    response["X-Robots-Tag"] = "noindex"
    response["Referrer-Policy"] = "no-referrer"
    return response


# --- share links (FR-117) -----------------------------------------------------------------------
@require_POST
def share_create(request, public_id):
    """JSON: the person's link to this report for someone who isn't signed in."""
    from zoneinfo import ZoneInfo

    from . import photos
    from .config import user_time_zone

    report = get_object_or_404(SpotterReport, public_id=public_id)
    try:
        link, token = photos.share_link(report, request.user)
    except PermissionError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=403)
    expires = ""
    if link.expires_at:
        zone = ZoneInfo(user_time_zone(request.user))
        expires = f"{link.expires_at.astimezone(zone):%Y-%m-%d %H:%M %Z}"
    return JsonResponse(
        {
            "ok": True,
            "url": request.build_absolute_uri(reverse("share", args=[token])),
            "expires": expires,
        }
    )


@require_POST
@login_required
def share_revoke(request, public_id):
    from . import photos

    report = get_object_or_404(SpotterReport, public_id=public_id)
    try:
        count = photos.revoke_all(report, request.user)
    except PermissionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, f"Report #{report.pk}: {count} share link{'s' if count != 1 else ''} revoked."
        )
    return _back(request)


@never_cache
@require_GET
def share_view(request, token):
    """One storm report, photos included, for someone holding its share link (FR-117)."""
    from . import access, photos
    from .feed import hazard_color
    from .observations import CATEGORIES, SOURCE_SHORT, describe

    link = photos.resolve(token)
    if link is None:
        return render(request, "reports/share_gone.html", status=404)
    report = (
        SpotterReport.objects.select_related("hazard", "submitted_by", "alert__event_type")
        .prefetch_related("observations")
        .get(pk=link.report_id)
    )
    who = access.reporter(report)
    context = {
        "r": report,
        "who": {"name": who["name"], "callsign": who["callsign"]},
        "color": hazard_color(report.hazard.code),
        "lines": [describe(o) for o in report.observations.all()],
        "category": CATEGORIES.get(report.category, ""),
        "source": SOURCE_SHORT.get(report.source, report.source),
        "link": link,
        **_photo_context(report, None, False, share=token),
    }
    response = render(request, "reports/share.html", context)
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "no-referrer"
    return response


@never_cache
@require_GET
def share_photo(request, token, pk, variant):
    from django.http import Http404

    from . import photos

    if variant not in ("full", "thumb"):
        raise Http404
    link = photos.resolve(token)
    if link is None:
        raise Http404("This link has expired or was revoked.")
    photo = get_object_or_404(link.report.photos, pk=pk, hidden_at__isnull=True)
    response = photos.serve(photo, variant)
    response["Referrer-Policy"] = "no-referrer"
    return response
