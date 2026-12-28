"""Net control screens (FR-13-16, 125-130) on the public site.

The net page polls one endpoint every few seconds (Config → Nets). It answers 204 when
nothing changed, otherwise every panel at once as htmx out-of-band swaps. Actions (check
in, log, disposition...) answer the same way, so the screen updates the moment you act. Typing
areas sit outside the swapped panels, so a refresh never eats what someone is typing.
"""

import json
import logging
from datetime import timedelta
from urllib.parse import unquote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.accounts import callsigns
from apps.alerts.models import Office
from apps.aprs.views import map_config as aprs_map_config
from apps.uls.views import check_config as callsign_check_config
from apps.uls.views import map_config as uls_map_config
from apps.whereabouts.views import map_config as people_map_config

from . import aar, access, config, notify, service
from .models import (
    STATION_KINDS,
    DispositionReason,
    Net,
    NetReport,
    NetSchedule,
    NetType,
    Organization,
    Repeater,
)

logger = logging.getLogger(__name__)


def _viewer_or_redirect(request):
    if not request.user.is_authenticated:
        return redirect(f"{reverse('account_login')}?next={request.get_full_path()}")
    if not access.can_view(request.user):
        return redirect("account_pending")
    return None


@never_cache
@login_required
def index(request):
    blocked = _viewer_or_redirect(request)
    if blocked:
        return blocked
    open_nets = list(access.open_nets().select_related("organization", "net_type"))
    for n in open_nets:
        n.ncs_shift = n.current_shift()
        n.can_take = n.is_waiting and access.can_take_over(request.user, n)
    allowed, reason, alert = access.start_check(request.user)
    from . import schedules

    sid = request.GET.get("schedule", "")
    pre = NetSchedule.objects.filter(pk=int(sid)).first() if sid.isdigit() else None
    upcoming = schedules.upcoming()
    now = timezone.now()
    upcoming = [
        {
            "at": at, "s": s, "now": at <= now, "summary": schedules.describe(s),
            "cancelled": at in s.cancelled_for,
            "may_cancel": access.can_schedule(request.user) or s.ncs_id == request.user.pk,
        }
        for at, s in upcoming
    ]  # fmt: skip
    context = {
        "open_nets": open_nets,
        "nets_sig": _nets_sig(open_nets),
        # Organizations with a net open now: a second net can't be opened for them.
        "busy_orgs": {n.organization_id for n in open_nets},
        "can_start": allowed,
        "start_reason": reason,
        "opened_under": alert,
        "qualifying": list(access.qualifying_alerts()[:5]),
        "has_role": access.has_role(request.user),
        "past": Net.objects.filter(status__in=[Net.Status.SECURED, Net.Status.CANCELLED])[:20],
        "organizations": Organization.objects.filter(is_active=True),
        "repeaters": Repeater.objects.filter(is_active=True),
        "offices": Office.objects.filter(is_selected=True).order_by("-is_primary", "code"),
        "default_name": pre.name if pre else f"Severe weather net {timezone.localdate():%Y-%m-%d}",
        "pre": pre,
        "pre_repeaters": set(pre.repeaters.values_list("pk", flat=True)) if pre else set(),
        "pre_offices": set(pre.offices.values_list("code", flat=True)) if pre else set(),
        "upcoming": upcoming,
        "can_schedule": access.can_schedule(request.user),
        "services": Net.Service.choices,
        "net_types": NetType.objects.filter(is_active=True),
        "acting": [
            (code, label, callsigns.choices(request.user, code))
            for code, label in Net.Service.choices
        ],
    }
    return render(request, "nets/index.html", context)


@login_required
def join(request):
    """The link in Slack posts: the scheduled net's page once it's open (without a schedule,
    the open net when there's just one), else the Nets page, which shows it when it opens."""
    sid = request.GET.get("schedule", "")
    open_nets = Net.objects.filter(status__in=Net.OPEN).order_by("-activated_at")
    if sid.isdigit():
        net = open_nets.filter(schedule_id=int(sid)).first()
    else:
        net = open_nets.first() if open_nets.count() == 1 else None
    if net is None:
        if sid.isdigit() or not open_nets.exists():
            messages.info(request, "The net isn't open yet. This page shows it when it opens.")
        return redirect("nets")
    return redirect("net", pk=net.pk)


SELF_KINDS = ("fixed", "mobile", "portable", "short", "standby")


@never_cache
@login_required
def check_in_link(request, pk):
    """The net's check-in link (owner request 2026-12-10): anyone signed in and approved
    checks themselves in by name, no radio needed (on a radio net, marked online)."""
    blocked = _viewer_or_redirect(request)
    if blocked:
        return blocked
    net = get_object_or_404(Net, pk=pk)
    mine = service.own_station(net, request.user) if net.is_open else None
    if request.method == "POST" and net.is_open and mine is None:
        kind = request.POST.get("kind", "fixed")
        try:
            station, _ = service.self_check_in(
                net, request.user, kind if kind in SELF_KINDS else "fixed",
                request.POST.get("location", ""),
            )  # fmt: skip
        except service.NetError as exc:
            messages.error(request, str(exc))
            return redirect("net-check-in", pk=net.pk)
        messages.success(request, f"You're checked in to {net.name} as {station.name}.")
        return redirect("net", pk=net.pk)
    from apps.accounts.callsigns import chat_name

    return render(request, "nets/check_in.html", {
        "net": net, "mine": mine, "name": chat_name(request.user),
        "kinds": [(k, STATION_KINDS[k][2]) for k in SELF_KINDS],
    })  # fmt: skip


@login_required
@require_POST
def start(request):
    blocked = _viewer_or_redirect(request)
    if blocked:
        return blocked
    offices = list(
        Office.objects.filter(is_selected=True, code__in=request.POST.getlist("offices"))
    )
    org_id = request.POST.get("organization", "")
    organization = (
        Organization.objects.filter(pk=int(org_id), is_active=True).first()
        if org_id.isdigit()
        else None
    )
    allowed, reason, alert = access.start_check(request.user, organization=organization)
    if not allowed:
        current = access.open_for(organization)
        messages.error(request, reason)
        return redirect("net", pk=current.pk) if current else redirect("nets")
    repeater_ids = [int(r) for r in request.POST.getlist("repeaters") if r.isdigit()]
    kind = request.POST.get("service", "amateur")
    type_id = request.POST.get("net_type", "")
    net_type = (
        NetType.objects.filter(pk=int(type_id), is_active=True).first()
        if type_id.isdigit()
        else None
    )
    if net_type is None:
        messages.error(request, "Choose the type of net.")
        return redirect("nets")
    try:
        net = service.activate(
            request.user,
            request.POST.get("name", ""),
            offices,
            repeaters=Repeater.objects.filter(pk__in=repeater_ids, is_active=True),
            organization=organization,
            notes=request.POST.get("notes", "").strip()[:2000],
            opened_under=alert,
            standby=request.POST.get("standby") == "1",
            schedule=NetSchedule.objects.filter(pk=int(request.POST.get("schedule") or 0)).first(),
            service=kind,
            net_type=net_type,
            acting_as=request.POST.get(f"acting_as_{kind}", ""),
        )
    except service.NetError as exc:
        messages.error(request, str(exc))
        current = access.open_for(organization)
        return redirect("net", pk=current.pk) if current else redirect("nets")
    notify.queue(net, "opened")
    shift = net.current_shift()
    opened = "Net opened on standby" if net.is_standby else "Net activated"
    messages.success(request, f"{opened}. You are NCS ({shift.callsign}).")
    return redirect("net", pk=net.pk)


def _take_over_as(user, net):
    """What they may operate as when taking (over) NCS; a scheduled net's planned callsign
    first when they may use it."""
    if not access.can_take_over(user, net):
        return []
    options = callsigns.choices(user, net.service)
    planned = net.schedule.ncs_callsign if net.schedule_id and net.schedule else ""
    if planned in options:
        options.remove(planned)
        options.insert(0, planned)
    return options


def _channel_choices(net):
    """GMRS channels for net control's picker: [(value, label)], each R channel once per
    repeater on it (the net's own repeaters first)."""
    from . import gmrs

    repeaters = sorted(
        Repeater.objects.filter(is_active=True, frequency_mhz__in=set(gmrs.CHANNELS.values())),
        key=lambda r: (not net.repeaters.filter(pk=r.pk).exists(), r.callsign),
    )
    out = []
    for key in gmrs.ORDER:
        if key.endswith("R"):
            on = [r for r in repeaters if r.frequency_mhz == gmrs.CHANNELS[key]]
            for r in on:
                tone = f" · {r.tone_label}" if r.tone_label else ""
                city = f" · {r.city}" if r.city else ""
                out.append((f"{key} {r.callsign}", f"{gmrs.label(key)} · {r.callsign}{tone}{city}"))
            if not on:
                out.append((key, f"{gmrs.label(key)} · repeater"))
        else:
            out.append((key, gmrs.label(key)))
    return out


def _version(net):
    """Log id plus the warning count (which changes without a log line)."""
    return f"{service.version(net)}-{_warning_count(net)}"


def _warning_count(net):
    if not net.is_open:
        return 0
    return (
        access.qualifying_alerts()
        .filter(event_type__name__iendswith=" warning", office__in=net.offices.all())
        .count()
    )


def _panels(request, net):
    """Context for every swapped panel."""
    user = request.user
    settings_ = config.get()
    operate = access.can_operate(user, net)
    shift = net.current_shift() if net.is_open else None
    stations = list(net.stations.filter(checked_out_at__isnull=True).order_by("checked_in_at"))
    from apps.accounts.presence import for_net

    live = for_net([st.user_id for st in stations])
    for st in stations:
        me = live.get(st.user_id) or {}
        dot = me.get("live")
        st.self_status = me.get("label", "")
        st.self_code = me.get("status", "")
        st.live = dot
        st.overdue = bool(st.en_route_eta and st.en_route_eta < timezone.now())
        where = dot["location"] if dot else st.location
        st.lat, st.lon = (where.y, where.x) if where is not None else (None, None)
    recent_out = list(
        net.stations.filter(checked_out_at__isnull=False).order_by("-checked_out_at")[
            : settings_["recent_checkouts"]
        ]
    )
    from apps.uls.verify import prime

    prime([s.callsign for s in stations + recent_out if s.callsign])  # FCC marks, one lookup
    queue = list(
        NetReport.objects.filter(net=net)
        .select_related("report__hazard", "reason")
        .prefetch_related("report__observations", "report__edits", "report__photos")
        .order_by("-added_at")
    )
    from apps.reports.feed import spotter_item

    for row in queue:
        row.item = spotter_item(row.report)
        # FR-66: the sender changed it; after net control acted on it, NCS should look again.
        edits = [e.edited_at for e in row.report.edits.all()]
        row.last_edit = max(edits) if edits else None
        row.edited_after = bool(
            row.last_edit and row.disposition_at and row.last_edit > row.disposition_at
        )
        row.photos = sum(1 for p in row.report.photos.all() if p.hidden_at is None)
    tasks = list(net.tasks.all())
    regulars_ctx = _regulars_context(net) if operate and net.is_open else {}
    from .keypoints import active as active_key_points
    from .models import KEY_POINT_KINDS

    return {
        **regulars_ctx,
        "key_points": list(active_key_points(net)),
        "key_point_kinds": [(k, label) for k, label, _, _ in KEY_POINT_KINDS],
        "net": net,
        "shift": shift,
        "operate": operate,
        "disposition_ok": access.can_disposition(user, net),
        "take_over_ok": access.can_take_over(user, net),
        "cancel_ok": access.can_cancel(user, net),
        "take_over_as": _take_over_as(user, net),
        "warning_count": _warning_count(net),
        "stations": stations,
        "freq_choices": (
            sorted(
                Repeater.objects.filter(is_active=True),
                key=lambda r: (not net.repeaters.filter(pk=r.pk).exists(), r.frequency_mhz),
            )
            if operate and net.service == Net.Service.AMATEUR
            else []
        ),
        "channel_choices": (
            _channel_choices(net) if operate and net.service == Net.Service.GMRS else []
        ),
        "standby_count": sum(1 for s in stations if s.status == "standby"),
        "recent_out": recent_out,
        "kinds": [(code, row[2], row[3], row[4][0]) for code, row in STATION_KINDS.items()],
        "queue": queue,
        "new_count": sum(1 for r in queue if r.state == "new"),
        "reasons": DispositionReason.objects.filter(is_active=True, applies_to="not_relayed"),
        "reject_reasons": DispositionReason.objects.filter(is_active=True, applies_to="rejected"),
        "tasks": tasks,
        "tasks_done": sum(1 for t in tasks if t.done_at),
        "log": list(net.log.select_related(None)[:200]),
        "note_kinds": service.NOTE_KINDS,
        # The check-in link (owner request 2026-12-10): for net control to share, and a
        # "Check me in" for anyone signed in who isn't checked in.
        "checkin_url": request.build_absolute_uri(reverse("net-check-in", args=[net.pk])),
        "mine": service.own_station(net, user) if net.is_open else None,
        "version": _version(net),
        "poll_seconds": settings_["poll_seconds"],
        "id_minutes": config.id_minutes(net, settings_),
        "id_due": (
            service.last_station_id(net) + timedelta(minutes=config.id_minutes(net, settings_))
            if net.is_active and config.id_minutes(net, settings_)
            else None
        ),
    }


@never_cache
@login_required
def net_page(request, pk):
    blocked = _viewer_or_redirect(request)
    if blocked:
        return blocked
    net = get_object_or_404(Net, pk=pk)
    context = _panels(request, net)
    context["map_config"] = _map_config(net, request.user, request)
    return render(request, "nets/net.html", context)


@never_cache
@login_required
def after_action(request, pk, fmt=""):
    """The net's after-action report (FR-18, FR-71): a printable page (print or save as
    PDF), or the log as CSV, or plain text for e-mail. Whoever may view nets may read it."""
    blocked = _viewer_or_redirect(request)
    if blocked:
        return blocked
    net = get_object_or_404(Net.objects.select_related("organization", "net_type"), pk=pk)
    if fmt not in ("", "csv", "txt"):
        raise Http404
    data = aar.build(net, request.user)
    if fmt:
        body = aar.to_csv(data) if fmt == "csv" else aar.to_text(data)
        kind = "text/csv" if fmt == "csv" else "text/plain"
        response = HttpResponse(body, content_type=f"{kind}; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{aar.filename(net, fmt)}"'
        return response
    return render(request, "nets/report.html", data)


REPORT_ID_PLACEHOLDER = "00000000-0000-0000-0000-000000000000"


def _map_config(net, user=None, request=None):
    from django.conf import settings

    from apps.alerts.radar import MAP_PRODUCTS, MAP_SOURCES
    from apps.alerts.radar import icao_prefixes as radar_icao_prefixes
    from apps.core import basemaps, layer_order, mapdata
    from apps.core.views import MAP_REFRESH_SECONDS, _home_center, my_places_config, playback_config
    from apps.placefiles.lists import catalog as place_list_catalog
    from apps.placefiles.views import catalog as placefile_catalog

    from .attach import area
    from .districts import catalog as district_catalog

    shape = area(net)
    center = (shape.centroid.y, shape.centroid.x) if shape is not None else _home_center()
    return {
        "dataUrl": reverse("map-data"),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "tileUrlDark": settings.MAP_TILE_URL_DARK,
        "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK or settings.MAP_TILE_ATTRIBUTION,
        "radarInfoUrl": reverse("map-radar"),
        "spcUrl": reverse("map-spc"),
        "outlooksUrl": reverse("map-outlooks"),
        "obsUrl": reverse("map-obs"),
        "gaugesUrl": reverse("map-gauges"),
        "nwrUrl": reverse("map-nwr"),
        **aprs_map_config(user),
        **uls_map_config(user),
        **callsign_check_config(),
        **people_map_config(user),
        "spcViews": [[v[0], v[3]] for v in mapdata.SPC_VIEWS],
        "radarSitesUrl": reverse("map-radar-sites"),
        # Radars outside the lower 48 aren't K: PABC (Alaska), PHKI (Hawaii), TJUA, RKSG ...
        "radarIcaoPrefixes": radar_icao_prefixes(),
        "radarProducts": [
            {"id": key, "label": p["label"], "site": p["site"]} for key, p in MAP_PRODUCTS.items()
        ],
        "radarSources": [[key, label] for key, label in MAP_SOURCES.items()],
        "alertDetailUrl": reverse("alert-detail", args=[0]),
        "layerOrder": layer_order.get(),
        "basemaps": basemaps.for_map(),
        "placefiles": placefile_catalog(user),
        "placeLists": place_list_catalog(user),
        **playback_config(user),
        "districts": district_catalog(),
        "districtsPage": reverse("districts") if getattr(user, "is_approved", False) else "",
        "distressUrl": reverse("map-distress") if getattr(user, "is_authenticated", False) else "",
        "placeListsUrl": reverse("place-lists") if getattr(user, "is_authenticated", False) else "",
        "placefilesManageUrl": (
            reverse("places-placefiles") if getattr(user, "is_authenticated", False) else ""
        ),
        "radarOpacity": settings.RADAR_OPACITY,
        "center": [round(center[0], 4), round(center[1], 4)],
        "reportHours": list(mapdata.REPORT_HOURS),
        "defaultReportHours": mapdata.DEFAULT_REPORT_HOURS,
        "refreshSeconds": MAP_REFRESH_SECONDS,
        "prefsKey": "sss.netmap",
        "reportDetailUrl": reverse("report-detail", args=[REPORT_ID_PLACEHOLDER]),
        "lsrDetailUrl": reverse("lsr-detail", args=[0]),
        "net": {"dataUrl": reverse("net-map", args=[net.pk]), "id": net.pk},
        **my_places_config(user, request),
    }


def _regulars_context(net):
    """Net control's Regulars list (nets.regulars). A failure here mustn't take the net
    control screen down: the list is left out, and the error logged."""
    from . import regulars

    try:
        rows = regulars.regulars(net)
        return {
            "regulars": rows,
            "regulars_by_county": regulars.by_county(rows),
            "regulars_days": regulars.window_days(net),
            "regulars_choices": config.REGULARS_DAYS,
            "regular_kinds": [
                (code, STATION_KINDS[code][2], STATION_KINDS[code][3])
                for code in ("fixed", "mobile", "portable", "short", "standby")
            ],
            "regular_more_kinds": [
                (code, STATION_KINDS[code][2], STATION_KINDS[code][3])
                for code in ("mobile_aprs", "mobile_sn")
            ],
        }
    except Exception:
        logger.exception("Regulars list for net %s", net.pk)
        return {"regulars_failed": True}


def _regions(request, net, status=200):
    response = render(request, "nets/_regions.html", {**_panels(request, net), "oob": True})
    response.status_code = status
    return response


@never_cache
@require_GET
def poll(request, pk):
    if not access.can_view(request.user):
        return HttpResponseForbidden()
    net = get_object_or_404(Net, pk=pk)
    if request.GET.get("v") == _version(net):
        return HttpResponse(status=204)
    return _regions(request, net)


def _error(request, net, message):
    """Only the message: nothing changed, and leaving the panels alone keeps whatever the
    person was filling in (e.g. a "not relayed" note) on screen."""
    response = HttpResponse(
        '<p id="net-error" class="net-error result err" hx-swap-oob="true" role="alert">'
        + _esc(message)
        + "</p>"
    )
    response["X-Net-Result"] = "error"
    return response


def _esc(text):
    from django.utils.html import escape

    return escape(text)


ACTIONS = {}


def action(name, disposition=False):
    def register(fn):
        ACTIONS[name] = (fn, disposition)
        return fn

    return register


@require_POST
def act(request, pk, name):
    """All net control actions (htmx POSTs)."""
    if name not in ACTIONS:
        return HttpResponse(status=404)
    net = get_object_or_404(Net, pk=pk)
    fn, is_disposition = ACTIONS[name]
    user = request.user
    # A checked-in person may log their own moves off and back on the net frequency.
    own = name in SELF_ACTIONS and user.is_authenticated and service.own_station(net, user)
    allowed = bool(own) or (
        access.can_disposition(user, net)
        if is_disposition
        else (
            access.can_take_over(user, net)
            if name == "take_over"
            else access.can_cancel(user, net)
            if name == "cancel"
            else access.can_operate(user, net)
        )
    )
    if not allowed:
        return HttpResponseForbidden("You can't do that on this net.")
    try:
        result = fn(request, net)
    except service.NetError as exc:
        net.refresh_from_db()
        return _error(request, net, str(exc))
    if isinstance(result, HttpResponse):
        return result
    net.refresh_from_db()
    response = _regions(request, net)
    response.content += b'<p id="net-error" class="net-error" hx-swap-oob="true"></p>'
    response["X-Net-Result"] = "ok"
    return response


def _int(request, key):
    value = request.POST.get(key, "")
    if not value.isdigit():
        raise service.NetError("Something was missing; refresh the page and try again.")
    return int(value)


@action("check_in")
def _check_in(request, net):
    service.check_in_many(
        net,
        request.user,
        request.POST.get("callsign", ""),
        request.POST.get("kind", "fixed"),
        request.POST.get("location", ""),
        lat=request.POST.get("lat"),
        lon=request.POST.get("lon"),
    )


@action("check_out")
def _check_out(request, net):
    service.check_out(net, request.user, _int(request, "station"))


@action("status")
def _status(request, net):
    service.set_status(net, request.user, _int(request, "station"), request.POST.get("kind"))


@action("locate")
def _locate(request, net):
    service.set_location(
        net,
        request.user,
        _int(request, "station"),
        request.POST.get("lat"),
        request.POST.get("lon"),
    )


@action("note")
def _note(request, net):
    service.add_note(
        net,
        request.user,
        request.POST.get("callsign", ""),
        request.POST.get("text", ""),
        traffic=request.POST.get("traffic") == "1",
        to=request.POST.get("to_station", ""),
        place=request.POST.get("place", ""),
        lat=request.POST.get("lat"),
        lon=request.POST.get("lon"),
    )


@action("note_locate")
def _note_locate(request, net):
    service.locate_note(
        net, request.user, _int(request, "entry"), request.POST.get("lat"), request.POST.get("lon")
    )


@action("key_point")
def _key_point(request, net):
    from . import keypoints

    keypoints.save(
        net,
        request.user,
        request.POST.get("kp_kind", ""),
        name=request.POST.get("name", ""),
        notes=request.POST.get("notes", ""),
        address=request.POST.get("address", ""),
        lat=request.POST.get("lat"),
        lon=request.POST.get("lon"),
        area=request.POST.get("area") or None,
        point_id=int(request.POST["point"]) if request.POST.get("point", "").isdigit() else None,
    )


@action("key_point_remove")
def _key_point_remove(request, net):
    from . import keypoints

    keypoints.remove(net, request.user, _int(request, "point"))


@action("task")
def _task(request, net):
    service.set_task(net, request.user, _int(request, "task"), request.POST.get("done") == "1")


@action("frequency")
def _frequency(request, net):
    service.set_frequency(
        net, request.user, request.POST.get("frequency", ""), qsy=request.POST.get("qsy") == "1"
    )


@action("station_id")
def _station_id(request, net):
    service.station_id(net, request.user)


@action("add_report")
def _add_report(request, net):
    from apps.reports.models import SpotterReport

    ref = request.POST.get("report", "").strip()
    report = None
    if ref.isdigit():
        report = SpotterReport.objects.filter(pk=int(ref)).first()
    else:
        try:
            report = SpotterReport.objects.filter(public_id=ref).first()
        except Exception:  # noqa: BLE001  not a UUID either
            report = None
    if report is None or report.moderation_status not in ("published", "approved"):
        raise service.NetError("No storm report with that number.")
    if service.attach_report(net, report, by=request.user, added="manual") is None:
        raise service.NetError("That report is already in the queue.")


@action("undo", disposition=True)
def _undo(request, net):
    service.undo_disposition(net, request.user, _int(request, "row"))


@action("disposition", disposition=True)
def _disposition(request, net):
    reason_id = request.POST.get("reason", "")
    reason = (
        DispositionReason.objects.filter(pk=int(reason_id)).first() if reason_id.isdigit() else None
    )
    service.disposition(
        net,
        request.user,
        _int(request, "row"),
        request.POST.get("value", ""),
        reason=reason,
        note=request.POST.get("note", ""),
    )


@action("take_over")
def _take_over(request, net):
    waiting = net.is_waiting
    service.take_over(net, request.user, request.POST.get("acting_as", ""))
    if waiting:  # taking NCS of a net waiting for one opens it
        notify.queue(net, "opened")


@action("regulars_days")
def _regulars_days(request, net):
    from . import regulars

    try:
        regulars.set_window(net, int(request.POST.get("days", "0")), request.user)
    except ValueError as exc:
        raise service.NetError("Pick one of the choices.") from exc


@action("standby")
def _standby(request, net):
    service.set_standby(net, request.user, True)


@action("resume")
def _resume(request, net):
    service.set_standby(net, request.user, False)


@action("secure")
def _secure(request, net):
    service.secure(net, request.user)
    notify.queue(net, "secured")
    messages.success(request, "Net secured. The net log is kept; dispositions can still be set.")
    response = HttpResponse("")
    response["HX-Redirect"] = reverse("net", args=[net.pk])
    return response


@action("cancel")
def _cancel(request, net):
    reason = request.POST.get("reason") or unquote(request.headers.get("HX-Prompt", ""))
    service.cancel(net, request.user, reason)
    notify.queue(net, "cancelled")
    messages.success(request, "Net cancelled. The net log is kept.")
    response = HttpResponse("")
    response["HX-Redirect"] = reverse("net", args=[net.pk])
    return response


@never_cache
@require_GET
def net_map(request, pk):
    """The net's own map layers (FR-130): queue reports (circles) and stations (squares)."""
    if not access.can_view(request.user):
        return HttpResponseForbidden()
    net = get_object_or_404(Net, pk=pk)
    from apps.core.mapdata import report_feature

    from . import keypoints

    rows = (
        NetReport.objects.filter(net=net, report__location__isnull=False)
        .exclude(disposition="rejected")
        .select_related("report__hazard")
        .prefetch_related("report__observations")
    )
    reports = []
    for row in rows:
        feature = report_feature(row.report)
        feature["properties"]["state"] = row.state
        reports.append(feature)
    from apps.core.mapdata import add_reporters

    add_reporters(reports)
    from apps.accounts.presence import for_net

    open_stations = list(net.stations.filter(checked_out_at__isnull=True).select_related("user"))
    live = for_net([s.user_id for s in open_stations])
    from apps.accounts.avatars import map_photos

    photos = map_photos(request.user, [s.user for s in open_stations if s.user_id])
    stations = []
    for s in open_stations:
        me = live.get(s.user_id) or {}
        dot = me.get("live")
        # The person's live tracking dot (FR-85; until their age-out), else where net
        # control put them.
        where = dot["location"] if dot else s.location
        if where is None:
            continue
        stations.append({
            "type": "Feature",
            "geometry": json.loads(where.geojson),
            "properties": {
                "callsign": s.label,
                "status": s.status,
                "kind": s.kind_label,
                "telemetry": s.telemetry,
                "place": s.location_text,
                "located": ("static" if dot["colour"] == "static" else "live")
                if dot else s.location_source,
                "accuracy": dot["accuracy"] if dot else None,
                "locatedAt": dot["at"].isoformat().replace("+00:00", "Z")
                if dot and dot["at"] else None,
                "age": dot["colour"] if dot else "",
                "tracking": bool(me.get("tracking")),
                "via": dot.get("source", "") if dot else "",
                "trailUrl": reverse("person-trail", args=[s.user_id]) if s.user_id else "",
                "photo": photos.get(s.user_id, ""),
                "self": me.get("label", ""),
                "enRoute": s.en_route_to,
                "eta": s.en_route_eta.isoformat().replace("+00:00", "Z")
                if s.en_route_eta else None,
                "since": s.checked_in_at.isoformat().replace("+00:00", "Z"),
            },
        })  # fmt: skip
    from apps.uls.verify import flag_bad

    flag_bad([f["properties"] for f in reports + stations])  # ❌ / ‼️ marker badges (FR-186)
    notes = [
        {
            "type": "Feature",
            "geometry": json.loads(e.location.geojson),
            "properties": {
                "id": e.pk,
                "kind": e.kind,
                "callsign": e.station_callsign,
                "to": e.to_station,
                "text": e.text[:300],
                "place": e.location_text,
                "at": e.at.isoformat().replace("+00:00", "Z"),
            },
        }  # fmt: skip
        for e in net.log.filter(kind__in=service.NOTE_KINDS, location__isnull=False)[:500]
    ]
    return JsonResponse(
        {
            "reports": {"type": "FeatureCollection", "features": reports},
            "stations": {"type": "FeatureCollection", "features": stations},
            "notes": {"type": "FeatureCollection", "features": notes},
            "keyPoints": keypoints.features(net),
        }
    )


@require_POST
def en_route(request, pk):
    """A checked-in person tells net control they're departing for somewhere, or that they've
        arrived (owner request 2026-12-08; from My status). Departing sets their status to In
        service, or the status they depart with (In service, Responding, Mobile, On site), and
    live tracking as they chose;
        arriving sets Home, Work or On site. Answers JSON: {"enRoute", "status", "tracking"}."""
    from apps.accounts import presence

    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in first."}, status=403)
    net = get_object_or_404(Net, pk=pk)
    data = json.loads(request.body or b"{}") if request.content_type == "application/json" \
        else request.POST  # fmt: skip
    place = data.get("place") or "other"
    try:
        if data.get("action") == "arrive":
            _, destination = service.arrive(net, request.user)
            # Arriving at Home or Work (picked from the list) sets that status.
            kind = {"Home": "home", "Work": "work"}.get(destination, "on_site")
            result = presence.update(request.user, kind)
        else:
            label = {"home": "Home", "work": "Work"}.get(place, data.get("destination", ""))
            status = data.get("status") or ""
            if status and status not in service.DEPART_STATUSES:
                raise service.NetError("Pick a status from the list.")
            if not status:
                now = presence.get(request.user).status
                status = now if now in service.DEPART_STATUSES else "in_service"
            service.depart(net, request.user, label, data.get("eta"),
                           status_label=service.DEPART_STATUSES[status])  # fmt: skip
            track = data.get("track")
            result = presence.update(request.user, status,
                                     tracking=None if track is None else bool(track))  # fmt: skip
    except service.NetError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    station = service.own_station(net, request.user)
    return JsonResponse({**result, "enRoute": service.en_route_info(station)})


SELF_ACTIONS = {"off_frequency", "on_frequency"}


def _station_for(request, net):
    """The station a self-service action is for: net control may name any; anyone else
    only acts for their own check-in."""
    if not request.POST.get("station"):
        return None
    station_id = _int(request, "station")
    if not access.can_operate(request.user, net):
        own = service.own_station(net, request.user)
        if own is None or own.pk != station_id:
            raise service.NetError("You can only log your own moves; net control logs others.")
    return station_id


@action("off_frequency")
def _off_frequency(request, net):
    where = request.POST.get("to") or request.headers.get("HX-Prompt", "")
    service.off_frequency(net, request.user, where, _station_for(request, net))


@action("on_frequency")
def _on_frequency(request, net):
    service.on_frequency(net, request.user, _station_for(request, net))


@action("arrived")
def _arrived(request, net):
    service.arrive(net, request.user, _int(request, "station"))


@never_cache
@require_GET
@never_cache
@require_GET
def net_status(request):
    """The open nets, for every page's top bar (static/js/net-status.js): it notices a net
    being opened, put on standby, made active or secured without a reload."""
    nets = list(access.open_nets()) if access.can_view(request.user) else []
    rows = []
    for net in nets:
        shift = net.current_shift()
        rows.append({
            "id": net.pk, "name": net.name, "status": net.status,
            "ncs": shift.callsign if shift else "", "url": reverse("net", args=[net.pk]),
        })  # fmt: skip
    return JsonResponse({"nets": rows, "net": rows[0] if len(rows) == 1 else None,
                         "sig": _nets_sig(nets), "url": reverse("nets")})  # fmt: skip


def _nets_sig(nets):
    """Changes when a net opens or closes, or its status or NCS changes."""
    parts = []
    for net in sorted(nets, key=lambda n: n.pk):
        shift = getattr(net, "ncs_shift", None) or net.current_shift()
        parts.append(f"{net.pk}:{net.status}:{shift.callsign if shift else ''}")
    return ",".join(parts)


@never_cache
@require_GET
def home_panel(request):
    """The home page's Net log panel, re-fetched when the open net changes."""
    from apps.core.context_processors import active_net

    return render(request, "nets/_home_panel.html", active_net(request))


def log_recent(request, pk):
    """The last few net log lines, for the home page's Log panel."""
    if not access.can_view(request.user):
        return HttpResponseForbidden()
    net = get_object_or_404(Net, pk=pk)
    return render(request, "nets/_log.html", {"net": net, "log": list(net.log.all()[:10])})


# --- Coordination districts (FR-76 to FR-78) -------------------------------------------------


@require_GET
def districts_page(request):
    """Every organization's districts, their counties and coordinators (signed in and
    approved: coordinators' contact details are for them)."""
    from apps.reports.access import can_see_details

    from . import districts

    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if not can_see_details(request.user):
        raise Http404
    return render(request, "nets/districts.html", {"orgs": districts.listing(contacts=True)})


@require_GET
def map_districts(request, org_id):
    """An organization's districts for the map: outlines for everyone; coordinators' phone
    and email only for signed-in, approved people."""
    from apps.reports.access import can_see_details

    from . import districts

    org = get_object_or_404(Organization, pk=org_id, is_active=True)
    level = request.GET.get("level", "district")
    if level not in ("org", "district", "county"):
        level = "district"
    response = JsonResponse(
        districts.features(org, contacts=can_see_details(request.user), level=level)
    )
    response["Cache-Control"] = "private, max-age=60"
    return response
