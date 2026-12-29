"""Admin-service configuration console (FR-32–36): Slack, streams, CWAs, status."""

import json
import logging
from datetime import timedelta
from urllib.parse import quote

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.alerts.models import Alert, EventType, Office, Zone
from apps.alerts.nws import NWSClient, NWSNotConfigured
from apps.alerts.offices import OfficeNotFound, add_office
from apps.core import status
from apps.core.crypto import SecretUnavailable, decrypt
from apps.placefiles.console import section_context as placefile_section
from apps.slack import relay
from apps.slack.delivery import DeliveryError
from apps.slack.manifest import app_manifest
from apps.slack.models import RelayStream, SlackConfig, SlackPost
from apps.slack.tasks import post_all_active as post_all_active_task
from apps.slack.tasks import refire_alerts as refire_alerts_task
from apps.slack.tasks import refire_everything as refire_everything_task
from apps.slack.tasks import refire_spc as refire_spc_task
from apps.slack.tasks import repost_history as repost_history_task

from .forms import (
    AccountNotifyForm,
    AddOfficeForm,
    EventTypeForm,
    NwwsConfigForm,
    PrivacyContactForm,
    PrivacyPolicyForm,
    SigninProviderForm,
    SlackConfigForm,
    StreamForm,
    TestMessageForm,
    TrustedWorkspaceForm,
)

logger = logging.getLogger(__name__)


def _config():
    return SlackConfig.objects.get_or_create(id=1)[0]


def _streams():
    order = [c.value for c in RelayStream.Code]
    return sorted(RelayStream.objects.all(), key=lambda s: order.index(s.code))


@staff_member_required
def index(request):
    return redirect("console:status")


# --- Status --------------------------------------------------------------------------------


@staff_member_required
def status_page(request):
    try:
        feeds = status.feeds()
    except Exception:  # Redis down: show the page anyway
        feeds = {}
    # Shown in the viewer's time zone, not as stored (UTC ISO text).
    from django.utils.dateparse import parse_datetime

    for item in feeds.values():
        item["at"] = parse_datetime(item.get("at") or "") if item.get("at") else None
    active = Alert.objects.filter(status=Alert.Status.ACTIVE).select_related("event_type")
    posted = {
        p.alert_id: p
        for p in SlackPost.objects.filter(alert__in=active, succeeded=True).order_by("posted_at")
    }
    from apps.alerts.spc import current_products

    spc_stream = RelayStream.objects.filter(code=RelayStream.Code.SPC).first()
    spc_rows = []
    for product in sorted(current_products(), key=lambda p: (p.kind, p.issued_at)):
        last = (
            SlackPost.objects.filter(
                stream=spc_stream,
                spc_product__kind=product.kind,
                spc_product__series_key=product.series_key,
            )
            .order_by("-posted_at")
            .first()
            if spc_stream
            else None
        )
        reason = relay.explain_spc(spc_stream, product) if spc_stream else "No SPC stream"
        spc_rows.append((product, last, reason))
    from apps.core import limits, upstream

    context = {
        "upstream": upstream.snapshot(),
        "limit_hits": limits.summary(),
        "spc_rows": spc_rows,
        "feeds": feeds,
        "active": [(a, posted.get(a.id)) for a in active.order_by("-last_sent_at")[:100]],
        "posts": SlackPost.objects.select_related("stream").order_by("-posted_at")[:50],
        "selected_offices": Office.objects.filter(is_selected=True).order_by("-is_primary", "code"),
    }
    return render(request, "console/status.html", context)


def _errorlog_context(request):
    from django.utils.dateparse import parse_datetime

    from apps.core import errorlog

    level = request.GET.get("level", "") if request.GET.get("level") == "error" else ""
    service = request.GET.get("service", "")[:40]
    try:
        rows = errorlog.entries(level=level, service=service)
        services = errorlog.services()
        error = ""
    except Exception as exc:  # Redis down: say so instead of failing the page
        rows, services, error = [], [], f"Error log unavailable: {exc.__class__.__name__}"
    for row in rows:
        row["at"] = parse_datetime(row.get("at") or "")
        row["first"] = parse_datetime(row.get("first") or "")
    try:
        events = status.events()
    except Exception as exc:  # Redis down
        events = [{"at": "", "message": f"Status store unavailable: {exc.__class__.__name__}"}]
    for item in events:
        item["at"] = parse_datetime(item.get("at") or "") if item.get("at") else None
    return {
        "events": events,
        "errorlog_rows": rows[:ERRORLOG_SHOWN],
        "errorlog_total": len(rows),
        "errorlog_services": services,
        "errorlog_level": level,
        "errorlog_service": service,
        "errorlog_error": error,
        "errorlog_live": request.GET.get("live", "1") != "0",
    }


ERRORLOG_SHOWN = 200


@staff_member_required
def errorlog_page(request):
    """Status → Errors & warnings, on a page of its own."""
    return render(request, "console/errors.html", _errorlog_context(request))


@staff_member_required
def errorlog_panel(request):
    """Status → Errors & warnings: refreshed every few seconds while Live is ticked."""
    return render(request, "console/_errorlog.html", _errorlog_context(request))


@staff_member_required
@require_POST
def errorlog_clear(request):
    from apps.core import errorlog

    try:
        errorlog.clear()
    except Exception:  # noqa: S110 - Redis down: the panel says so
        pass
    return render(request, "console/_errorlog.html", _errorlog_context(request))


# --- Slack ---------------------------------------------------------------------------------


def _streams_section(section):
    """Config → Slack Streams, scrolled to one section and opened."""
    return redirect(reverse("console:streams") + f"?open={section}#{section}")


def _slack_context(form=None):
    config = _config()
    return {
        "slack_form": form or SlackConfigForm(initial={"delivery_method": config.delivery_method}),
        "config": config,
        "has_token": bool(config.bot_token_encrypted),
    }


@staff_member_required
def slack_page(request):
    """Delivery settings live in Config → Slack Streams → Delivery Configuration."""
    if request.method == "POST":
        form = SlackConfigForm(request.POST)
        if not form.is_valid():
            return _streams_render(request, slack_form=form, open_section="delivery")
        form.save(_config(), request.user)
        messages.success(request, "Slack settings saved.")
    return _streams_section("delivery")


@staff_member_required
@require_POST
def slack_verify(request):
    config = _config()
    try:
        token = decrypt(config.bot_token_encrypted)
        if not token:
            raise DeliveryError("No bot token saved yet.")
        info = relay.make_bot(token).auth_test()
    except (DeliveryError, SecretUnavailable) as exc:
        return render(request, "console/_result.html", {"ok": False, "detail": str(exc)})
    config.team_id = info.get("team_id", "")
    config.team_name = info.get("team", "")
    config.bot_user_id = info.get("user_id", "")
    config.save(update_fields=["team_id", "team_name", "bot_user_id", "modified_at"])
    detail = f"Connected to workspace “{config.team_name}” as bot user {info.get('user', '?')}."
    return render(request, "console/_result.html", {"ok": True, "detail": detail})


def _base_urls(request):
    """(public, admin) base URLs, for OAuth callback URLs to register with providers."""
    from django.conf import settings

    here = request.build_absolute_uri("/").rstrip("/")
    return settings.PUBLIC_BASE_URL, settings.ADMIN_BASE_URL or here


@staff_member_required
def slack_manifest(request):
    method = request.GET.get("method") or _config().delivery_method
    public, admin_url = _base_urls(request)
    redirect_urls = [f"{base}/accounts/slack/login/callback/" for base in (public, admin_url)]
    body = json.dumps(app_manifest(method, redirect_urls=redirect_urls), indent=2)
    response = HttpResponse(body, content_type="application/json")
    response["Content-Disposition"] = (
        'attachment; filename="storm-spotter-suite-slack-manifest.json"'
    )
    return response


# --- Streams -------------------------------------------------------------------------------


def _stream_card(request, stream, form=None, result=None):
    form = form or StreamForm(
        stream=stream,
        initial={
            "is_enabled": stream.is_enabled,
            "channel_id": stream.channel_id,
            "product_types": stream.product_types,
            "spc_min_category": stream.spc_min_category,
            "include_report_link": stream.include_report_link,
            "split_by_cwa": stream.split_by_cwa,
            "event_types": stream.event_types.all(),
        },
    )
    return render(
        request,
        "console/_stream_card.html",
        {
            "stream": stream,
            "form": form,
            "result": result,
            "config": _config(),
            "has_webhook": bool(stream.webhook_url_encrypted),
        },
    )


def _streams_render(request, slack_form=None, open_section=""):
    from apps.console.forms import CWA_STREAMS

    streams = list(_streams())
    cards = {s.code: _stream_card(request, s).content.decode() for s in streams}
    context = {
        **_slack_context(slack_form),
        **_test_messages_context(),
        **_test_warnings_context(user=request.user),
        "cards": _cards_context(),
        "cwa_cards": [cards[s.code] for s in streams if s.code in CWA_STREAMS],
        "national_cards": [cards[s.code] for s in streams if s.code not in CWA_STREAMS],
        "cwa_streams": [s for s in streams if s.code in CWA_STREAMS],
        "national_streams": [s for s in streams if s.code not in CWA_STREAMS],
        "open": open_section or request.GET.get("open", ""),
    }
    return render(request, "console/streams.html", context)


@staff_member_required
def streams_page(request):
    return _streams_render(request)


@staff_member_required
@require_POST
def stream_save(request, code):
    stream = get_object_or_404(RelayStream, code=code)
    form = StreamForm(request.POST, stream=stream)
    if not form.is_valid():
        return _stream_card(request, stream, form=form)
    with transaction.atomic():
        enabling = form.save(request.user, timezone.now())
    note = "Saved." + (
        " Enabled — alerts already active were baselined, not posted." if enabling else ""
    )
    return _stream_card(request, stream, result={"ok": True, "detail": note})


@staff_member_required
@require_POST
def stream_test(request, code):
    stream = get_object_or_404(RelayStream, code=code)
    ok, detail = relay.send_test(stream)
    return _stream_card(request, stream, result={"ok": ok, "detail": detail})


@staff_member_required
@require_POST
def post_all_active(request):
    post_all_active_task.delay()
    count = Alert.objects.filter(status=Alert.Status.ACTIVE).count()
    detail = (
        f"Queued: {count} active alert(s) and the current SPC outlooks/discussions over your "
        "CWAs will be posted if not already in their channels. Check Status for results."
    )
    return render(request, "console/_result.html", {"ok": True, "detail": detail})


# --- CWAs ----------------------------------------------------------------------------------


def _cwa_table(request, form=None, result=None):
    zone_counts = (
        Zone.objects.filter(cwa=OuterRef("code")).values("cwa").annotate(n=Count("*")).values("n")
    )
    offices = (
        Office.objects.filter(is_listed=True)
        .annotate(zone_count=Coalesce(Subquery(zone_counts), 0))
        .order_by("-is_primary", "-is_selected", "code")
    )
    return render(
        request,
        "console/_cwa_table.html",
        {"offices": offices, "form": form or AddOfficeForm(), "result": result},
    )


@staff_member_required
def cwas_page(request):
    from apps.alerts import wide

    return render(
        request,
        "console/cwas.html",
        {
            "table": _cwa_table(request).content.decode(),
            "reach": wide.reach(),
            "reach_choices": list(wide.REACH_CHOICES.items()),
            "wide": wide.summary(),
        },
    )


@staff_member_required
@require_POST
def cwa_reach(request):
    """How far the live map's alerts reach (Slack and history stay the selected CWAs)."""
    from apps.alerts import wide

    value = request.POST.get("reach", "")
    if value not in wide.REACH_CHOICES:
        messages.error(request, "Choose one of the options.")
    else:
        wide.set_reach(value, request.user)
        messages.success(request, f"Map alerts: {wide.REACH_CHOICES[value]}.")
    return redirect(reverse("console:cwas") + "#map-reach")


@staff_member_required
@require_POST
def cwa_add(request):
    form = AddOfficeForm(request.POST)
    if not form.is_valid():
        return _cwa_table(request, form=form)
    try:
        office = add_office(form.cleaned_data["code"], NWSClient())
    except NWSNotConfigured:
        return _cwa_table(
            request,
            form=form,
            result={"ok": False, "detail": "NWS_USER_AGENT is not set; can't look up offices."},
        )
    except OfficeNotFound as exc:
        return _cwa_table(request, form=form, result={"ok": False, "detail": str(exc)})
    detail = f"Added {office.code} — {office.name} ({', '.join(office.states) or 'no states'})."
    return _cwa_table(request, result={"ok": True, "detail": detail})


@staff_member_required
@require_POST
def cwa_toggle(request, code):
    with transaction.atomic():
        office = get_object_or_404(Office.objects.select_for_update(), code=code)
        office.is_selected = not office.is_selected
        if not office.is_selected:
            office.is_primary = False
        office.save(update_fields=["is_selected", "is_primary"])
    return _cwa_table(request)


@staff_member_required
@require_POST
def cwa_primary(request, code):
    with transaction.atomic():
        Office.objects.filter(is_primary=True).update(is_primary=False)
        office = get_object_or_404(Office, code=code)
        office.is_selected = office.is_primary = True
        office.save(update_fields=["is_selected", "is_primary"])
    return _cwa_table(request)


@staff_member_required
@require_POST
def cwa_remove(request, code):
    """Take an office off the list: deleted if nothing refers to it, otherwise unlisted
    (deselected, history kept; adding it again brings it back). Its still-active alerts
    leave the map and aren't posted any more. If it was primary, the next selected office
    becomes primary."""
    from django.db.models import ProtectedError, RestrictedError

    with transaction.atomic():
        office = get_object_or_404(Office.objects.select_for_update(), code=code)
        was_primary = office.is_primary
        how = "removed"
        try:
            with transaction.atomic():
                if office.nets.exists():
                    raise ProtectedError("used by nets", [])
                office.delete()
        except (ProtectedError, RestrictedError):
            office.is_selected = office.is_primary = office.is_listed = False
            office.save(update_fields=["is_selected", "is_primary", "is_listed"])
            how = "removed from the list (its alerts and reports are kept for the record)"
        if was_primary:
            nxt = Office.objects.filter(is_selected=True).order_by("code").first()
            if nxt is not None:
                nxt.is_primary = True
                nxt.save(update_fields=["is_primary"])
    detail = f"{code} {how}. Add it again any time."
    if was_primary:
        detail += f" Primary is now {nxt.code}." if nxt else " No office is primary now."
    return _cwa_table(request, result={"ok": True, "detail": detail})


# --- Event types (emoji + map colour) --------------------------------------------------------


def _event_row(request, event, form=None, saved=False):
    from apps.slack.maps import DEFAULT_HAZARD_HEX, nws_default_color

    return render(
        request,
        "console/_event_type_row.html",
        {
            "event": event,
            # A colour picker can't show "blank" (browsers render it black), so start it at
            # the default grey the map would use anyway.
            "form": form
            or EventTypeForm(
                instance=event,
                prefix=f"e{event.id}",
                initial={"color_hex": event.color_hex or DEFAULT_HAZARD_HEX},
            ),
            "saved": saved,
            "nws_color": nws_default_color(event.name),
            "default_color": DEFAULT_HAZARD_HEX,
        },
    )


@staff_member_required
def event_types_page(request):
    """The Event types search (htmx); the section itself is on Config → Map."""
    query = request.GET.get("q", "").strip()
    if not request.headers.get("HX-Request"):
        return _map_section("event-types")
    rows = _event_type_rows(request, query)
    return render(
        request, "console/_event_type_rows.html", {"rows": rows, "query": query, "count": len(rows)}
    )


def _event_type_rows(request, query=""):
    events = EventType.objects.all()
    if query:
        events = events.filter(name__icontains=query)
    events = events.order_by(Coalesce("priority", 9999), "name")
    return [_event_row(request, e).content.decode() for e in events]


def _map_section(section):
    return redirect(reverse("console:map") + f"?open={section}#{section}")


@staff_member_required
def map_page(request):
    """Config → Map: Event types and Map layers (drawing order), each a collapsible section."""
    from apps.core import layer_order

    rows = _event_type_rows(request)
    names = layer_order.labels()
    order = layer_order.get()
    # Each site-wide placefile gets a row to move on its own, starting where "pf:*" is.
    loose = [k for k in names if k.startswith("pf:") and k != "pf:*" and k not in order]
    at = order.index("pf:*") + 1
    order[at:at] = loose
    return render(
        request,
        "console/map.html",
        {
            "rows": rows,
            "query": "",
            "count": len(rows),
            "layer_rows": [(key, names[key]) for key in order],
            "top_layer": names[order[0]] if order else "",
            "open": request.GET.get("open", ""),
            "location": _location_context(),
            "basemap_rows": _basemap_rows(),
            "alert_map": _alert_map_context(),
            "obs": _obs_context(),
            "playback": _playback_context(),
            "auto_radar": _auto_radar_context(),
            "radar_colours": _radar_colours_context(),
        },
    )


def _playback_context():
    from apps.core import playback

    return {
        "settings": playback.get(),
        "max_hours": playback.MAX_HOURS_CHOICES,
        "max_days": playback.MAX_DAYS_CHOICES,
        "radar": playback.RADAR_CHOICES,
        "steps": playback.STEP_CHOICES,
    }


def _auto_radar_context():
    from apps.alerts import auto_radar

    return {"settings": auto_radar.get(), "hours": auto_radar.POSITION_HOURS_CHOICES}


@staff_member_required
@require_POST
def auto_radar_settings(request):
    """Config → Map → Automatic radar: how recent a position must be to choose the radar."""
    from apps.alerts import auto_radar

    try:
        hours = int(request.POST.get("position_hours", ""))
    except ValueError:
        hours = -1
    auto_radar.save(by=request.user, position_hours=hours)
    messages.success(request, "Automatic radar settings saved.")
    return _map_section("auto-radar")


@staff_member_required
@require_POST
def playback_settings(request):
    """Config → Map → Playback (FR-98): window limits and where past radar comes from."""
    from apps.core import playback

    def _int(name):
        try:
            return int(request.POST.get(name, ""))
        except ValueError:
            return -1

    playback.save(
        by=request.user,
        max_hours=_int("max_hours"),
        max_days=_int("max_days"),
        radar=request.POST.get("radar", ""),
        step=_int("step"),
    )
    messages.success(request, "Playback settings saved.")
    return _map_section("playback")


def _colour_bar(stops):
    """CSS gradient and end labels for a palette's colour bar."""
    if not stops:
        return {"css": "", "low": "", "high": ""}
    lo, hi = stops[0][0], stops[-1][0]
    span = (hi - lo) or 1
    parts = [f"{color} {100 * (value - lo) / span:.1f}%" for value, color, _label in stops]
    labelled = [label for _v, _c, label in stops if label]
    return {
        "css": "linear-gradient(to right, " + ", ".join(parts) + ")",
        "low": labelled[0] if labelled else f"{lo:g}",
        "high": labelled[-1] if labelled else f"{hi:g}",
    }


def _radar_colours_context():
    from apps.alerts import palettes

    rows = []
    for row in palettes.rows():
        rows.append({
            **row,
            "items": [
                {"palette": p, "bar": _colour_bar(p.scale())} for p in row["palettes"]
            ],
        })  # fmt: skip
    return {"rows": rows, "moments": list(palettes.MOMENTS.items())}


@staff_member_required
@require_POST
def radar_colours(request):
    """Config → Map → Radar colours (FR-89): the default per moment, and GR2Analyst-format
    palettes added or removed."""
    from apps.alerts import palettes

    action = request.POST.get("action", "")
    if action == "defaults":
        palettes.set_defaults(
            {m: request.POST.get(f"default_{m}", "") for m in palettes.MOMENTS}, by=request.user
        )
        messages.success(request, "Default radar colours saved.")
    elif action == "add":
        text = request.POST.get("text", "")
        upload = request.FILES.get("file")
        if upload:
            if upload.size > palettes.MAX_TEXT:
                messages.error(request, "That file is too big for a palette (20 KB at most).")
                return _map_section("radar-colours")
            text = upload.read().decode("utf-8", errors="replace")
        try:
            palette = palettes.add(
                request.POST.get("name", ""),
                text,
                request.POST.get("moment") or None,
                by=request.user,
            )
        except palettes.PaletteError as exc:
            messages.error(request, f"Palette not added: {exc}")
        else:
            label = palettes.MOMENTS[palette.moment].lower()
            messages.success(request, f"Added {palette.name} for {label}.")
    elif action == "remove":
        palettes.remove(request.POST.get("palette", ""), by=request.user)
        messages.success(request, "Palette removed. Anyone using it gets the site default.")
    return _map_section("radar-colours")


def _obs_context():
    from apps.alerts import conditions

    return {**conditions.config(), "sources": list(conditions.SOURCES.items())}


@staff_member_required
@require_POST
def obs_settings(request):
    """Config → Map → Observations (FR-58): the preferred source and the fallback."""
    from apps.alerts import conditions

    primary = request.POST.get("primary", "")
    fallback = request.POST.get("fallback", "")
    if primary not in conditions.SOURCES or fallback not in set(conditions.SOURCES) | {""}:
        messages.error(request, "Pick the sources from the lists.")
    else:
        conditions.save_config(primary, "" if fallback == primary else fallback, by=request.user)
        messages.success(request, "Observation sources saved; the next poll uses them.")
    return _map_section("observations")


def _basemap_rows():
    from apps.core import basemaps

    saved = basemaps.get()
    return [
        {"kind": k, "name": n, "value": saved[k], "choices": basemaps.choices(k)}
        for k, n in basemaps.NAMES.items()
    ]


def _alert_map_context():
    from apps.core import basemaps

    return {"style": basemaps.alert_style(), "styles": basemaps.ALERT_STYLES.items()}


@staff_member_required
@require_POST
def alert_map_settings(request):
    """Config → Map → Base maps → Slack alert maps (owner request 2026-12-19)."""
    from apps.core import basemaps

    try:
        basemaps.save_alert_style(request.POST.get("style", ""), by=request.user)
    except ValueError:
        messages.error(request, "Pick a map style from the list.")
    else:
        messages.success(request, "Slack alert map style saved; the next alert map uses it.")
    return _map_section("base-maps")


@staff_member_required
@require_POST
def basemap_settings(request):
    """Config → Map → Base maps (FR-93): each base map's preferred source and fallback."""
    from apps.core import basemaps

    values, problems = {}, []
    for kind, name in basemaps.NAMES.items():
        allowed = [v for v, _ in basemaps.choices(kind)]
        primary = request.POST.get(f"{kind}_primary", "")
        fallback = request.POST.get(f"{kind}_fallback", "")
        typed = request.POST.get(f"{kind}_url", "").strip()
        url = basemaps.clean_url(typed)
        if primary not in allowed + ["off"] or fallback not in allowed + [""]:
            problems.append(f"{name}: pick the sources from the lists.")
        if typed and not url:
            problems.append(
                f"{name}: the custom URL must be https and contain {{z}}, {{x}} and {{y}}."
            )
        if basemaps.CUSTOM in (primary, fallback) and not url:
            problems.append(f"{name}: a custom source needs its tile URL.")
        values[kind] = {
            "primary": primary,
            "fallback": "" if fallback == primary else fallback,
            "url": url,
            "attribution": request.POST.get(f"{kind}_attribution", "").strip()[:300],
            "hybrid": request.POST.get(f"{kind}_hybrid") == "on",
        }
    if problems:
        for p in problems:
            messages.error(request, p)
    else:
        basemaps.save(values, by=request.user)
        messages.success(request, "Base maps saved. Maps pick them up when next opened.")
    return _map_section("base-maps")


def _location_context():
    from apps.accounts import presence

    cfg = presence.config()
    return {
        **cfg,
        "mode_label": presence.RECORD_MODES[cfg["record_mode"]],
        "modes": list(presence.RECORD_MODES.items()),
        "day_choices": presence.HISTORY_LIMIT_CHOICES,
    }


@staff_member_required
@require_POST
def location_settings(request):
    """Config → Map → Location tracking (FR-85; owner decision 2026-12-08)."""
    from apps.accounts import presence

    mode = request.POST.get("record_mode", "")
    try:
        days = int(request.POST.get("history_days", ""))
    except ValueError:
        days = 0
    if mode in presence.RECORD_MODES and days in presence.HISTORY_LIMIT_CHOICES:
        presence.save_config(by=request.user, record_mode=mode, history_days=days)
        messages.success(request, "Location tracking settings saved.")
    else:
        messages.error(request, "Pick a recording choice and a history limit from the lists.")
    return _map_section("location-tracking")


@staff_member_required
@require_POST
def event_type_save(request, pk):
    event = get_object_or_404(EventType, pk=pk)
    form = EventTypeForm(request.POST, instance=event, prefix=f"e{event.id}")
    if not form.is_valid():
        return _event_row(request, event, form=form)
    form.save(request.user)
    return _event_row(request, event, saved=True)


@staff_member_required
@require_POST
def event_type_reset_color(request, pk):
    from apps.slack.maps import nws_default_color

    event = get_object_or_404(EventType, pk=pk)
    event.color_hex = nws_default_color(event.name) or ""
    event.modified_by = request.user
    event.save(update_fields=["color_hex", "modified_by", "modified_at"])
    return _event_row(request, event, saved=True)


@staff_member_required
@require_POST
def alerts_refire(request):
    """Re-post selected (or all) active NWS alerts as new Slack messages (FR-110)."""
    if request.POST.get("all"):
        ids, what = None, "all active alerts"
    else:
        ids = [int(i) for i in request.POST.getlist("alert") if i.isdigit()]
        if not ids:
            return render(
                request, "console/_result.html", {"ok": False, "detail": "Tick at least one alert."}
            )
        what = f"{len(ids)} selected alert(s)"
    refire_alerts_task.delay(ids)
    detail = (
        f"Queued: re-posting {what} as new Slack messages. Later updates will edit every copy "
        "and reply on the newest. Results appear under Status → Errors & warnings → Events."
    )
    return render(request, "console/_result.html", {"ok": True, "detail": detail})


HISTORY_LIMIT = 50


def _history_day(text, default):
    from datetime import date

    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return default


@staff_member_required
def alert_history(request):
    """Status → Alert history (FR-110): ended alerts for the selected CWAs, to re-post one
    from the stored history. Dates are in the viewer's local time."""
    from datetime import datetime, time

    zone = timezone.get_current_timezone()
    today = timezone.localdate()
    start = _history_day(request.GET.get("start"), today - timedelta(days=7))
    end = _history_day(request.GET.get("end"), today)
    if end < start:
        start, end = end, start
    event = request.GET.get("event", "")
    q = request.GET.get("q", "").strip()[:100]
    alerts = Alert.objects.exclude(status=Alert.Status.ACTIVE).filter(
        Q(office__isnull=True) | Q(office__is_selected=True),
        first_sent_at__gte=datetime.combine(start, time.min, zone),
        first_sent_at__lt=datetime.combine(end + timedelta(days=1), time.min, zone),
    )
    if event.isdigit():
        alerts = alerts.filter(event_type_id=int(event))
    if q:
        alerts = alerts.filter(Q(area_desc__icontains=q) | Q(event_key__icontains=q))
    total = alerts.count()
    rows = list(alerts.select_related("event_type").order_by("-first_sent_at")[:HISTORY_LIMIT])
    context = {
        "rows": rows,
        "total": total,
        "limit": HISTORY_LIMIT,
        "start": start,
        "end": end,
        "event": event,
        "q": q,
        "event_types": EventType.objects.filter(alerts__isnull=False).distinct().order_by("name"),
    }
    return render(request, "console/_alert_history.html", context)


@staff_member_required
@require_POST
def alert_history_repost(request):
    ids = [int(i) for i in request.POST.getlist("alert") if i.isdigit()]
    if not ids:
        return render(
            request, "console/_result.html", {"ok": False, "detail": "Tick at least one alert."}
        )
    repost_history_task.delay(ids)
    detail = (
        f"Queued: posting {len(ids)} alert(s) from the history to Slack, each marked as not in "
        "effect. Results appear under Status → Errors & warnings → Events."
    )
    return render(request, "console/_result.html", {"ok": True, "detail": detail})


@staff_member_required
@require_POST
def spc_refire(request):
    """Re-post selected (or all current) SPC outlooks/MDs as new Slack messages."""
    if request.POST.get("all"):
        ids, what = None, "all current SPC products"
    else:
        ids = [int(i) for i in request.POST.getlist("spc") if i.isdigit()]
        if not ids:
            return render(
                request,
                "console/_result.html",
                {"ok": False, "detail": "Tick at least one product."},
            )
        what = f"{len(ids)} selected SPC product(s)"
    refire_spc_task.delay(ids)
    detail = (
        f"Queued: re-posting {what} as new Slack messages (only those over your CWAs). Later "
        "SPC reissues will edit every copy and reply on the newest. Results appear under "
        "Status → Errors & warnings → Events."
    )
    return render(request, "console/_result.html", {"ok": True, "detail": detail})


@staff_member_required
@require_POST
def refire_everything(request):
    refire_everything_task.delay()
    detail = (
        "Queued: re-posting every active NWS alert and every current SPC outlook/discussion over "
        "your CWAs as new Slack messages. Results appear under Status → Errors & warnings → Events."
    )
    return render(request, "console/_result.html", {"ok": True, "detail": detail})


# --- Test messages ---------------------------------------------------------------------------


def _test_messages_context():
    from apps.alerts.models import Office
    from apps.slack.testing import CATEGORIES

    streams = {s.code: s for s in RelayStream.objects.all()}
    destinations = {
        key: (
            streams[code].get_code_display(),
            (streams[code].channel_id
             or ("webhook" if streams[code].webhook_url_encrypted else "not set"))
            + (" (split by CWA)" if streams[code].split_by_cwa else ""),
        )
        for key, (_, code) in CATEGORIES.items()
        if code in streams
    }  # fmt: skip
    recent = (
        SlackPost.objects.filter(action="test").select_related("stream").order_by("-posted_at")[:10]
    )
    primary = Office.objects.filter(is_primary=True).values_list("code", flat=True).first()
    return {
        "test_form": TestMessageForm(
            initial={"category": "alert", "variant": "new", "office": primary}
        ),
        "destinations": destinations,
        "recent_tests": recent,
    }


@staff_member_required
def test_messages_page(request):
    """Test messages live in Config → Slack Streams → Test messages."""
    return _streams_section("test-messages")


@staff_member_required
@require_POST
def test_messages_send(request):
    from apps.slack.testing import send_test_message

    form = TestMessageForm(request.POST)
    if not form.is_valid():
        errors = "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items())
        return render(request, "console/_result.html", {"ok": False, "detail": errors})
    ok, detail = send_test_message(
        form.cleaned_data["category"],
        form.options(),
        sent_by=request.user.get_username(),
        stream_code=form.cleaned_data.get("stream") or None,
        office=form.cleaned_data.get("office") or None,
    )
    return render(request, "console/_result.html", {"ok": ok, "detail": detail})


# --- Alert cards (owner request 2026-12-19) ------------------------------------------------


def _cards_context():
    from apps.slack import cards

    cfg = cards.get()
    names = list(
        EventType.objects.filter(is_active=True).order_by("priority", "name")
        .values_list("name", flat=True)
    )  # fmt: skip
    chosen = set(cfg["here_types"])
    return {
        "cfg": cfg,
        "layouts": cards.LAYOUTS.items(),
        "small_maps": cards.SMALL_MAPS.items(),
        "types": [(n, n in chosen) for n in names if n in chosen]
        + [(n, False) for n in names if n not in chosen],
    }


@staff_member_required
@require_POST
def alert_cards_save(request):
    """Config → Slack Streams → Alert cards: layout, small maps, mentions, @here."""
    from apps.slack import cards

    layout = request.POST.get("layout", "")
    small = request.POST.get("small_maps", "")
    if layout not in cards.LAYOUTS or small not in cards.SMALL_MAPS:
        messages.error(request, "Pick the layout and map size from the lists.")
        return _streams_section("alert-cards")
    known = set(EventType.objects.values_list("name", flat=True))
    cards.save({
        "layout": layout, "small_maps": small,
        "mention_inside": bool(request.POST.get("mention_inside")),
        "here_types": [n for n in request.POST.getlist("here_types") if n in known],
    }, by=request.user)  # fmt: skip
    messages.success(request, "Alert card settings saved; the next alert post uses them.")
    return _streams_section("alert-cards")


# --- Test warnings (owner request 2026-12-19) ----------------------------------------------


def _test_warnings_map():
    from django.conf import settings

    from apps.core import basemaps
    from apps.core.views import _home_center

    return {
        "center": list(_home_center()),
        "lookupUrl": reverse("console:test-warning-lookup"),
        "tileUrl": settings.MAP_TILE_URL,
        "tileAttribution": settings.MAP_TILE_ATTRIBUTION,
        "tileUrlDark": settings.MAP_TILE_URL_DARK,
        "tileAttributionDark": settings.MAP_TILE_ATTRIBUTION_DARK or settings.MAP_TILE_ATTRIBUTION,
        "basemaps": basemaps.for_map(),
    }


def _test_warning_rows(user):
    """Recent test warnings; for active ones this person can see, whether they're inside
    and will get a direct message and a pop-up (and why not)."""
    from apps.alerts import testwarn
    from apps.whereabouts import mine

    now = timezone.now()
    rows = []
    for alert in testwarn.recent():
        end = alert.ends_at or alert.expires_at
        active = alert.status == Alert.Status.ACTIVE and (end is None or end > now)
        check = inside = None
        if active and user is not None and testwarn.can_see(alert, user):
            try:
                check = mine.check(user, alert, now)
            except Exception as exc:  # noqa: BLE001  the list still shows, with the error
                logger.exception("Test warning check failed for alert %s", alert.pk)
                check = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        if active:
            inside = _test_warning_inside(alert)
        rows.append({"alert": alert, "active": active, "check": check, "inside": inside})
    return rows


def _test_warning_inside(alert):
    """Everyone and everything inside, as an administrator sees it (People positions'
    Everyone, Home and Work of those who allow it, public place lists in alerts, FCC)."""
    from apps.whereabouts import config as people_config
    from apps.whereabouts import inside

    try:
        data = inside.shared(alert)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Couldn't list who is inside test warning %s", alert.pk)
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return {
        "rows": data["people"] + data["homes"] + data["places"] + data["fcc"],
        "fcc_count": data["fcc_count"],
        "people_on": data["people_on"] and people_config.get()["enabled"],
    }


def _people_dots():
    """Everyone People positions places now (administrators: all of them), for the test
    warning map: [{name, calls, source, lat, lon}]."""
    from apps.whereabouts import resolve

    try:
        placed, _covered = resolve.placed("everyone")
    except Exception:  # noqa: BLE001  the map still works without them
        logger.exception("Couldn't place people for the test warning map")
        return []
    return [
        {"name": p.name, "calls": ", ".join(c for c in p.calls if c),
         "source": resolve.SOURCES.get(source, source), "lat": lat, "lon": lon}
        for p, source, _at, lat, lon in placed
    ]  # fmt: skip


def _test_warnings_context(result=None, values=None, user=None):
    from apps.alerts import testwarn

    return {
        "tw_map": _test_warnings_map(),
        "tw_active": {"shapes": testwarn.active_shapes(), "people": _people_dots()},
        "tw_types": testwarn.event_types(),
        "tw_radii": testwarn.RADIUS_CHOICES.items(),
        "tw_minutes": testwarn.MINUTES_CHOICES.items(),
        "tw_recent": _test_warning_rows(user),
        "tw_result": result,
        "tw": values or {"radius": 10, "minutes": 30},
        "now": timezone.now(),
    }


def _test_warnings_render(request, result=None, values=None):
    return render(request, "console/_test_warnings_side.html",
                  _test_warnings_context(result, values, request.user))  # fmt: skip


@staff_member_required
def test_warning_list(request):
    """The Recent test warnings list, refreshed every 20 s."""
    return render(request, "console/_test_warnings_list.html",
                  _test_warnings_context(user=request.user))  # fmt: skip


@staff_member_required
@require_POST
def test_warning_create(request):
    from apps.alerts import testwarn

    post = request.POST
    values = {
        "where": post.get("where", "").strip()[:200], "event_type": post.get("event_type", ""),
        "radius": post.get("radius", ""), "minutes": post.get("minutes", ""),
        "public": bool(post.get("public")), "channel": bool(post.get("channel")),
    }  # fmt: skip
    try:
        event_type = EventType.objects.filter(pk=int(values["event_type"] or 0)).first()
        radius, minutes = int(values["radius"]), int(values["minutes"])
    except ValueError:
        event_type = None
    if (
        event_type is None
        or radius not in testwarn.RADIUS_CHOICES
        or (minutes not in testwarn.MINUTES_CHOICES)
    ):
        return _test_warnings_render(
            request, {"ok": False, "detail": "Choose an alert type, size and length."}, values
        )
    geom = None
    try:
        corners = json.loads(post.get("shape") or "[]")
        if corners:
            geom = testwarn.drawn(corners)
            spot = geom.point_on_surface
            lat, lon = spot.y, spot.x
            label = values["where"] or "a drawn area"
        else:
            lat, lon, label = testwarn.resolve(values["where"])
    except (testwarn.TestWarningError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, testwarn.TestWarningError) else "Draw it again."
        return _test_warnings_render(request, {"ok": False, "detail": detail}, values)
    alert = testwarn.create(event_type, lat, lon, label, request.user, radius_km=radius,
                            minutes=minutes, public=values["public"], geom=geom)  # fmt: skip
    who = "everyone signed in" if values["public"] else "only you"
    coords = f"{lat:.4f}, {lon:.4f}"
    shape = (f"over a drawn area ({label})" if geom
             else f"around {label}" + ("" if label == coords else f" ({coords})"))  # fmt: skip
    detail = (f"Test {event_type.name} made {shape}, seen by "
              f"{who}, for {testwarn.MINUTES_CHOICES[minutes]}. Direct messages go out within "
              "30 seconds to those inside who chose this type.")  # fmt: skip
    ok = True
    if values["channel"]:
        from apps.slack.testing import TestError, send_test_warning

        try:
            sent, note = send_test_warning(alert, request.user.get_username())
        except TestError as exc:
            sent, note = False, str(exc)
        ok = sent
        detail += f" Slack channel: {note}"
    return _test_warnings_render(request, {"ok": ok, "detail": detail}, {**values, "where": ""})


@staff_member_required
def test_warning_lookup(request):
    """Centre the test warning map: {ok, lat, lon, label} or {ok: false, error}."""
    from django.http import JsonResponse

    from apps.alerts import testwarn

    try:
        lat, lon, label = testwarn.resolve(request.GET.get("q", "")[:200])
    except testwarn.TestWarningError as exc:
        return JsonResponse({"ok": False, "error": str(exc)})
    return JsonResponse({"ok": True, "lat": lat, "lon": lon, "label": label})


@staff_member_required
@require_POST
def test_warning_end(request, pk):
    from apps.alerts import testwarn

    alert = get_object_or_404(Alert.with_tests, pk=pk, is_test=True)
    testwarn.end(alert)
    return _test_warnings_render(request, {"ok": True, "detail": "Test warning ended."})


# --- Polling intervals ----------------------------------------------------------------------


def _polling_rows():
    from apps.core import polling

    effective, custom = polling.intervals(), polling.overrides()
    try:
        last = polling.last_runs()
    except Exception:
        last = {}
    from apps.core import upstream

    return [
        {
            "feed": feed,
            "seconds": effective[feed.key],
            "custom": feed.key in custom,
            "last": last.get(feed.key),
            "cooldown": upstream.cooldown_remaining(feed.host) if feed.host else 0,
            "blocked": bool(feed.host) and upstream.pause_reason(feed.host) == "blocked",
        }
        for feed in polling.FEEDS
    ]


def _nwws_context(form=None):
    """Config → Polling's NWWS-OI section: login form, connection, recent warnings."""
    from apps.alerts.ingest import find_twin
    from apps.alerts.models import AlertVersion, NwwsConfig

    config = NwwsConfig.get()
    form = form or NwwsConfigForm(
        initial={
            "is_enabled": config.is_enabled,
            "username": config.username,
            "server": config.server,
            "text_first": config.text_first,
        }
    )
    try:
        feed = status.feeds().get("nwws")
    except Exception:
        feed = None
    since = timezone.now() - timedelta(days=7)
    recent = (
        AlertVersion.objects.filter(source=AlertVersion.Source.NWWS, received_at__gte=since)
        .select_related("alert__event_type")
        .order_by("-received_at")[:15]
    )
    rows = []
    for version in recent:
        twin = find_twin(version.alert, version.vtec, version.sent_at, version.source)
        rows.append(
            {
                "version": version,
                "api_after": (
                    int((twin.received_at - version.received_at).total_seconds()) if twin else None
                ),
            }
        )
    return {
        "form": form,
        "config": config,
        "has_password": bool(config.password_encrypted),
        "feed": feed,
        "rows": rows,
    }


@staff_member_required
def nwws_page(request):
    """Saves the NWWS-OI section of Config → Polling (where it's shown)."""
    from apps.alerts.models import NwwsConfig

    if request.method != "POST":
        return redirect(reverse("console:polling") + "?nwws=open#nwws")
    form = NwwsConfigForm(request.POST)
    if form.is_valid():
        form.save(NwwsConfig.get(), request.user)
        messages.success(
            request, "NWWS-OI settings saved; the listener picks them up within a minute."
        )
        return redirect(reverse("console:polling") + "?nwws=open#nwws")
    return render(
        request,
        "console/polling.html",
        {
            "rows": _polling_rows(),
            "nwws": _nwws_context(form),
            "nwws_open": True,
            "pf": placefile_section(),
        },
    )


@staff_member_required
def polling_page(request):
    return render(
        request,
        "console/polling.html",
        {
            "rows": _polling_rows(),
            "nwws": _nwws_context(),
            "nwws_open": request.GET.get("nwws") == "open",
            "pf": placefile_section(),
            "pf_open": request.GET.get("placefiles") == "open",
            **_spc_source_context(),
        },
    )


def _spc_source_context():
    from apps.alerts import spc_source
    from apps.core import upstream

    return {
        "spc_src": spc_source.config(),
        "spc_src_choices": list(spc_source.SOURCES.items()),
        "spc_src_paused": [
            (upstream.label(h), upstream.cooldown_remaining(h), upstream.pause_reason(h))
            for h in spc_source.hosts()
            if upstream.cooldown_remaining(h)
        ],
    }


@staff_member_required
@require_POST
def spc_source_save(request):
    """Config → Polling → SPC outlooks and MDs: the preferred source and the fallback."""
    from apps.alerts import spc_source

    primary = request.POST.get("primary", "")
    fallback = request.POST.get("fallback", "")
    if primary not in spc_source.SOURCES or fallback not in set(spc_source.SOURCES) | {""}:
        messages.error(request, "Pick the sources from the lists.")
    else:
        spc_source.save_config(primary, "" if fallback == primary else fallback, request.user)
        messages.success(request, "SPC sources saved; the next poll uses them.")
    return redirect(reverse("console:polling") + "#spc-source")


@staff_member_required
@require_POST
def polling_save(request, key):
    from apps.core import polling

    if key not in polling.FEEDS_BY_KEY:
        return HttpResponse(status=404)
    if request.POST.get("reset"):
        polling.reset_interval(key)
        note = "Reset to default."
    else:
        try:
            seconds = int(request.POST.get("seconds", ""))
        except ValueError:
            return render(
                request, "console/_result.html", {"ok": False, "detail": "Enter whole seconds."}
            )
        applied = polling.set_interval(key, seconds, request.user)
        note = f"Saved: every {applied} s" + (
            " (adjusted to the allowed range)." if applied != seconds else "."
        )
    return render(request, "console/_polling_rows.html", {"rows": _polling_rows(), "note": note})


@staff_member_required
@require_POST
def polling_run(request, key):
    """Config → Polling → Fetch now: start one feed at once."""
    from apps.core import polling

    if key not in polling.FEEDS_BY_KEY:
        return HttpResponse(status=404)
    feed = polling.run_now(key)
    note = f"Started: {feed.label}. Its result shows on Status in a few seconds."
    return render(request, "console/_polling_rows.html", {"rows": _polling_rows(), "note": note})


# --- Sign-in ---------------------------------------------------------------------------------


def _signin_context(request, forms_by_provider=None, workspace_form=None):
    from django.conf import settings

    from apps.accounts import signin

    public, admin_url = _base_urls(request)
    cards = []
    for provider in signin.PROVIDERS:
        config = signin.provider_config(provider.id)
        form = (forms_by_provider or {}).get(provider.id) or SigninProviderForm(
            config=config, prefix=provider.id
        )
        cards.append(
            {
                "provider": provider,
                "config": config,
                "form": form,
                "callbacks": [
                    f"{base}/accounts/{provider.id}/login/callback/" for base in (public, admin_url)
                ],
            }
        )
    ours = signin.our_slack_team()
    return {
        "cards": cards,
        "password_enabled": signin.password_enabled(),
        "our_team": ours,
        "workspaces": signin.trusted_workspaces(),
        "workspace_form": workspace_form or TrustedWorkspaceForm(),
        "email_configured": bool(settings.EMAIL_CONFIGURED),
        "public_base": public,
        "admin_base": admin_url,
    }


@staff_member_required
def signin_page(request):
    return render(request, "console/signin.html", _signin_context(request))


@staff_member_required
@require_POST
def signin_provider_save(request, provider_id):
    from apps.accounts import signin

    if provider_id not in signin.PROVIDERS_BY_ID:
        return HttpResponse(status=404)
    config = signin.provider_config(provider_id)
    form = SigninProviderForm(request.POST, config=config, prefix=provider_id)
    if not form.is_valid():
        return render(request, "console/signin.html", _signin_context(request, {provider_id: form}))
    signin.save_provider(
        provider_id,
        enabled=form.cleaned_data["enabled"],
        client_id=form.cleaned_data["client_id"],
        secret=form.cleaned_data["client_secret"],
        tenant=form.cleaned_data.get("tenant", ""),
        user=request.user,
    )
    label = signin.PROVIDERS_BY_ID[provider_id].label
    state = "on" if form.cleaned_data["enabled"] else "off"
    messages.success(request, f"{label} sign-in saved ({state}).")
    return redirect("console:signin")


@staff_member_required
@require_POST
def signin_password_save(request):
    from apps.accounts import signin

    enabled = bool(request.POST.get("enabled"))
    signin.set_password_enabled(enabled, request.user)
    messages.success(
        request, "Email + password sign-in " + ("turned on." if enabled else "turned off.")
    )
    return redirect("console:signin")


@staff_member_required
@require_POST
def signin_workspace_add(request):
    from apps.accounts import signin

    form = TrustedWorkspaceForm(request.POST)
    if not form.is_valid():
        return render(request, "console/signin.html", _signin_context(request, workspace_form=form))
    signin.add_trusted_workspace(
        form.cleaned_data["team_id"], form.cleaned_data["label"], request.user
    )
    messages.success(request, f"Trusted Slack workspace {form.cleaned_data['team_id']} added.")
    return redirect("console:signin")


@staff_member_required
@require_POST
def signin_workspace_remove(request, team_id):
    from apps.accounts import signin

    signin.remove_trusted_workspace(team_id, request.user)
    messages.success(request, f"Removed {team_id} from the trusted workspaces.")
    return redirect("console:signin")


# --- Accounts (approval) ---------------------------------------------------------------------


def _accounts_context(
    request, add_form=None, notify_form=None, reject_forms=None, privacy_form=None
):
    from apps.accounts import approval, privacy
    from apps.accounts.forms import AddPersonForm, RejectForm
    from apps.accounts.models import User
    from apps.accounts.signin import our_slack_team

    rows = []
    gov = approval.public_safety_auto()
    for user in approval.pending_users().prefetch_related("phones", "emailaddress_set"):
        addresses = list(user.emailaddress_set.all())
        rows.append(
            {
                "user": user,
                "emails": [e.email for e in addresses] or [user.email],
                # A verified email in a trusted public safety domain (FR-80).
                "public_safety_email": next(
                    (
                        e.email
                        for e in addresses
                        if e.verified and approval.domain_matches(e.email, gov["domains"])
                    ),
                    "",
                ),
                "phones": [p.number for p in user.phones.all()],
                "via": approval.request_summary(user),
                "reject_form": (reject_forms or {}).get(user.pk)
                or RejectForm(prefix=f"r{user.pk}"),
            }
        )
    decided = (
        User.objects.exclude(approval_decided_at__isnull=True)
        .select_related("approval_decided_by")
        .order_by("-approval_decided_at")[:15]
    )
    cfg = approval.notify_settings()
    query = request.GET.get("q", "").strip()
    people = User.objects.filter(approval_status=User.Approval.APPROVED, is_active=True)
    if query:
        people = people.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(username__icontains=query)
            | Q(callsign__icontains=query)
            | Q(email__icontains=query)
        )
    else:
        # Without a search: the people already marked, then everyone else most recent first.
        people = people.order_by(F("trained_spotter_at").desc(nulls_last=True), "-date_joined")
    people = list(people.select_related("trained_spotter_by").prefetch_related("groups")[:50])
    ncs_ids = set(
        User.objects.filter(groups__name=approval.NET_CONTROL_ROLE).values_list("pk", flat=True)
    )
    for p in people:
        p.has_net_control = p.pk in ncs_ids
        p.site_role = approval.site_role(p)
        p.is_public_safety = any(g.name == approval.PUBLIC_SAFETY_ROLE for g in p.groups.all())
        p.is_developer = any(g.name == approval.DEVELOPER_ROLE for g in p.groups.all())
    from django.conf import settings

    from apps.accounts.deactivation import deactivated_users
    from apps.accounts.suspension import open_suspensions

    return {
        "query": query,
        "people": people,
        "public_base": settings.PUBLIC_BASE_URL,
        "suspensions": list(open_suspensions()[:200]),
        "deactivated": list(deactivated_users()[:100]),
        "site_roles": list(approval.SITE_ROLES.items()),
        "admin_count": User.objects.filter(is_active=True)
        .filter(Q(groups__name="administrator") | Q(is_superuser=True))
        .distinct()
        .count(),
        "public_safety_count": User.objects.filter(
            groups__name=approval.PUBLIC_SAFETY_ROLE
        ).count(),
        "net_control_count": len(ncs_ids),
        "developer_count": User.objects.filter(groups__name=approval.DEVELOPER_ROLE).count(),
        "trained_count": User.objects.filter(trained_spotter_at__isnull=False).count(),
        "rows": rows,
        "decided": decided,
        "add_form": add_form or AddPersonForm(),
        "notify_form": notify_form
        or AccountNotifyForm(initial={"channel_id": cfg.get("channel_id", "")}),
        "has_webhook": bool(cfg.get("webhook")),
        "gov_auto": gov,
        "gov_auto_domains": "\n".join(gov["domains"]),
        "gov_auto_modes": list(approval.GOV_AUTO_MODES.items()),
        **_photo_settings_context(),
        "slack_auto_mode": approval.slack_auto_approve_mode(),
        "slack_auto_modes": list(approval.SLACK_AUTO_MODES.items()),
        "our_team": our_slack_team(),
        "delivery_method": _config().delivery_method,
        "privacy_form": privacy_form or PrivacyContactForm(initial=privacy.contact()),
    }


@staff_member_required
def accounts_page(request):
    return render(request, "console/accounts.html", _accounts_context(request))


@staff_member_required
@require_POST
def account_approve(request, pk):
    from apps.accounts import approval
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.PENDING)
    approval.approve(user, request.user, trained=bool(request.POST.get("trained")))
    messages.success(request, f"Approved {user.get_full_name() or user.username}.")
    return redirect("console:accounts")


@staff_member_required
@require_POST
def account_trained(request, pk):
    """Mark or unmark an approved person as a trained spotter."""
    from apps.accounts import approval
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.APPROVED)
    trained = request.POST.get("trained") == "1"
    approval.set_trained_spotter(user, request.user, trained)
    name = user.get_full_name() or user.username
    messages.success(
        request,
        f"{name} is {'now marked' if trained else 'no longer marked'} as a trained spotter.",
    )
    query = request.POST.get("q", "")
    return redirect(
        reverse("console:accounts") + (f"?q={quote(query)}" if query else "") + "#trained"
    )


def _back_to_people(request):
    query = request.POST.get("q", "")
    return redirect(
        reverse("console:accounts") + (f"?q={quote(query)}" if query else "") + "#trained"
    )


@staff_member_required
@require_POST
def account_site_role(request, pk):
    """Administrator / moderator / standard, from Config → Accounts."""
    from apps.accounts import approval
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.APPROVED)
    role = request.POST.get("role", "")
    name = user.get_full_name() or user.username
    try:
        approval.set_site_role(user, request.user, role)
    except approval.RoleError as exc:
        messages.error(request, f"{name}: {exc}")
    else:
        messages.success(request, f"{name} is now {approval.SITE_ROLES[role].lower()}.")
    return _back_to_people(request)


def _photo_settings_context():
    from apps.accounts import avatars
    from apps.accounts.models import Avatar

    counts = {
        row["source"]: row["n"] for row in Avatar.objects.values("source").annotate(n=Count("pk"))
    }
    return {
        "photo_cfg": avatars.get_config(),
        "photo_orders": list(avatars.ORDERS.items()),
        "photo_max_mb": avatars.MAX_MB,
        "photo_counts": [
            (avatars.SOURCE_LABELS[k], counts.get(k, 0)) for k in avatars.SOURCE_LABELS
        ],
    }


@staff_member_required
@require_POST
def account_photos(request):
    """Config → Accounts → Profile photos (FR-94, FR-180)."""
    from apps.accounts import avatars

    try:
        max_mb = int(request.POST.get("max_mb", ""))
    except ValueError:
        max_mb = avatars.DEFAULTS["max_mb"]
    order = request.POST.get("order", "")
    avatars.save_config(
        {
            "uploads": request.POST.get("uploads") == "on",
            "order": order if order in avatars.ORDERS else avatars.DEFAULTS["order"],
            "max_mb": max(avatars.MAX_MB[0], min(max_mb, avatars.MAX_MB[1])),
        },
        by=request.user,
    )
    messages.success(request, "Profile photo settings saved.")
    return redirect(reverse("console:accounts") + "#photos")


@staff_member_required
@require_POST
def account_photos_fetch(request):
    """Fetch everyone's sign-in photos now (they also update at each sign-in)."""
    from apps.accounts import avatars

    count = avatars.refresh_everyone()
    messages.success(
        request,
        f"Fetching sign-in photos for {count} linked account{'s' if count != 1 else ''} in the "
        "background.",
    )
    return redirect(reverse("console:accounts") + "#photos")


@staff_member_required
@require_POST
def account_public_safety_auto(request):
    """Who gets the Public safety / EMA / NWS role automatically (FR-80)."""
    from apps.accounts import approval

    mode = request.POST.get("mode", "")
    if mode not in approval.GOV_AUTO_MODES:
        messages.error(request, "Choose what happens for trusted email domains.")
        return redirect("console:accounts")
    raw = request.POST.get("domains", "")
    domains = approval.normalize_domains(raw)
    if raw.strip() and not domains:
        messages.error(
            request, "None of those look like email domains (e.g. .gov or ema.example.org)."
        )
        return redirect("console:accounts")
    approval.save_public_safety_auto(mode, domains, request.user)
    messages.success(request, "Public safety role settings saved.")
    return redirect(reverse("console:accounts") + "#public-safety-auto")


@staff_member_required
@require_POST
def account_developer(request, pk):
    """Grant or remove the Developer role (API keys, FR-123)."""
    from apps.accounts import approval
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.APPROVED)
    on = request.POST.get("on") == "1"
    approval.set_developer(user, request.user, on)
    name = user.get_full_name() or user.username
    messages.success(request, f"{name} {'now has' if on else 'no longer has'} the Developer role.")
    return _back_to_people(request)


@staff_member_required
@require_POST
def account_public_safety(request, pk):
    """Grant or remove the Public safety / EMA / NWS role."""
    from apps.accounts import approval
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.APPROVED)
    on = request.POST.get("on") == "1"
    approval.set_public_safety(user, request.user, on)
    name = user.get_full_name() or user.username
    messages.success(
        request,
        f"{name} {'now has' if on else 'no longer has'} the Public safety / EMA / NWS role.",
    )
    return _back_to_people(request)


@staff_member_required
@require_POST
def account_lift(request, pk):
    """Lift a suspension or ban (administrators can lift any)."""
    from apps.accounts import suspension as susp
    from apps.accounts.models import UserSuspension

    row = get_object_or_404(UserSuspension, pk=pk, lifted_at__isnull=True)
    try:
        susp.lift(row, request.user)
        messages.success(request, f"Lifted for {row.user.get_full_name() or row.user.username}.")
    except susp.SuspendError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("console:accounts") + "#suspended")


@staff_member_required
@require_POST
def account_reactivate(request, pk):
    """FR-119: only an administrator can bring back a self-deactivated account."""
    from apps.accounts import deactivation
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, deactivated_at__isnull=False)
    deactivation.reactivate(user, request.user)
    messages.success(request, f"{user.get_full_name() or user.username} is reactivated.")
    return redirect(reverse("console:accounts") + "#deactivated")


@staff_member_required
@require_POST
def account_net_control(request, pk):
    """Grant or remove the Net control role."""
    from apps.accounts import approval
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.APPROVED)
    on = request.POST.get("on") == "1"
    approval.set_net_control(user, request.user, on)
    name = user.get_full_name() or user.username
    if on and not user.callsign:
        messages.warning(
            request, f"{name} has the Net control role, but needs a callsign to act as NCS."
        )
    else:
        messages.success(
            request, f"{name} {'now has' if on else 'no longer has'} the Net control role."
        )
    if request.POST.get("back") == "nets":
        return redirect(reverse("console:nets") + "#role")
    query = request.POST.get("q", "")
    return redirect(
        reverse("console:accounts") + (f"?q={quote(query)}" if query else "") + "#trained"
    )


@staff_member_required
@require_POST
def nets_role_add(request):
    """Config → Nets: give the Net control role by callsign, username or email."""
    from django.db.models import Q

    from apps.accounts import approval
    from apps.accounts.models import User

    who = request.POST.get("who", "").strip()
    found = (
        User.objects.filter(approval_status=User.Approval.APPROVED, is_active=True)
        .filter(Q(callsign__iexact=who) | Q(username__iexact=who) | Q(email__iexact=who))
        .distinct()
        if who
        else User.objects.none()
    )
    if len(found) != 1:
        messages.error(
            request,
            f"No approved account matches “{who}”."
            if not found
            else f"More than one account matches “{who}”.",
        )
        return redirect(reverse("console:nets") + "#role")
    user = found[0]
    approval.set_net_control(user, request.user, True)
    name = user.get_full_name() or user.username
    if user.callsign:
        messages.success(request, f"{name} now has the Net control role.")
    else:
        messages.warning(
            request, f"{name} has the Net control role, but needs a callsign to act as NCS."
        )
    return redirect(reverse("console:nets") + "#role")


@staff_member_required
@require_POST
def account_reject(request, pk):
    from apps.accounts import approval
    from apps.accounts.forms import RejectForm
    from apps.accounts.models import User

    user = get_object_or_404(User, pk=pk, approval_status=User.Approval.PENDING)
    form = RejectForm(request.POST, prefix=f"r{pk}")
    if not form.is_valid():
        return render(
            request, "console/accounts.html", _accounts_context(request, reject_forms={pk: form})
        )
    approval.reject(user, request.user, form.cleaned_data["reason"])
    messages.success(request, f"Rejected the request from {user.get_full_name() or user.username}.")
    return redirect("console:accounts")


@staff_member_required
@require_POST
def account_add(request):
    from apps.accounts.forms import AddPersonForm

    form = AddPersonForm(request.POST)
    if not form.is_valid():
        return render(request, "console/accounts.html", _accounts_context(request, add_form=form))
    user = form.save(request.user)
    messages.success(
        request,
        f"Created an approved account for {user.get_full_name()} ({user.email}). They can sign "
        "in with Slack, Google or Microsoft using that email, or set a password with "
        "\u201cForgot password\u201d.",
    )
    return redirect("console:accounts")


@staff_member_required
@require_POST
def account_settings(request):
    from apps.accounts import approval

    form = AccountNotifyForm(request.POST)
    if not form.is_valid():
        return render(
            request, "console/accounts.html", _accounts_context(request, notify_form=form)
        )
    approval.save_notify_settings(
        form.cleaned_data["channel_id"],
        form.cleaned_data["webhook_url"],
        request.user,
        clear_webhook=form.cleaned_data["clear_webhook"],
    )
    mode = request.POST.get("slack_auto_approve", "")
    if mode in approval.SLACK_AUTO_MODES:
        approval.set_slack_auto_approve_mode(mode, request.user)
    messages.success(request, "Account request settings saved.")
    return redirect("console:accounts")


@staff_member_required
def privacy_policy(request):
    from apps.accounts import policies, privacy

    custom = policies.privacy_override()
    default = policies.default_policy(policies.PRIVACY)
    current = custom or default or ""
    form = PrivacyPolicyForm(
        request.POST if request.method == "POST" else None,
        initial={"markdown": current, "revision": policies.digest(current)},
    )
    preview = None
    if request.method == "POST":
        action = request.POST.get("action")
        restore = action == "restore" and bool(default and custom)
        if restore or (action == "publish" and form.is_valid()):
            text = None if restore else form.cleaned_data["markdown"]
            if policies.publish_privacy(text, request.user, request.POST.get("revision")):
                messages.success(
                    request,
                    "Default policy restored." if restore else "Site policy published.",
                )
                return redirect("console:privacy-policy")
            form.add_error(None, "The policy changed. Copy your edits, then reload to review it.")
        elif form.is_valid():
            preview = policies.render_markdown(form.cleaned_data["markdown"])
    return render(
        request,
        "console/privacy_policy.html",
        {
            "form": form,
            "preview": preview,
            "custom": bool(custom),
            "can_restore": bool(custom and default),
            "privacy_contact": privacy.contact(),
        },
    )


@staff_member_required
@require_POST
def account_privacy(request):
    """Config → Accounts → Privacy requests: who handles them for this site."""
    from apps.accounts import privacy

    form = PrivacyContactForm(request.POST)
    if not form.is_valid():
        return render(
            request, "console/accounts.html", _accounts_context(request, privacy_form=form)
        )
    privacy.save(form.cleaned_data["name"], form.cleaned_data["email"], request.user)
    messages.success(request, "Privacy contact saved.")
    return redirect(reverse("console:accounts") + "#privacy")


@staff_member_required
@require_POST
def account_notify_test(request):
    from apps.accounts import approval

    ok = approval.notify_new_request(request.user, test=True)
    detail = (
        "Test notice sent."
        if ok
        else (
            "Nothing sent: set a channel (bot) or webhook URL first, or check "
            "Status → Errors & warnings → Events."
        )
    )
    return render(request, "console/_result.html", {"ok": ok, "detail": detail})


@staff_member_required
def nets_page(request):
    """Config → Nets: who may start a net, refresh speed, roster length."""
    from apps.accounts.models import CallsignAuthority
    from apps.nets import config
    from apps.nets.models import (
        ChecklistTemplate,
        DispositionReason,
        District,
        NetType,
        Organization,
        Repeater,
    )

    from .forms import NetSettingsForm

    if request.method == "POST":
        form = NetSettingsForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            config.save(
                request.user,
                start_rule=data["start_rule"],
                poll_seconds=int(data["poll_seconds"]),
                recent_checkouts=data["recent_checkouts"],
                id_minutes=int(data["id_minutes"]),
                gmrs_id_minutes=int(data["gmrs_id_minutes"]),
                notice_stream=data["notice_stream"],
                regulars_days=data["regulars_days"] or config.get()["regulars_days"],
            )
            messages.success(request, "Net settings saved.")
            return redirect("console:nets")
    else:
        form = NetSettingsForm(initial=config.get())
    counts = {
        "organizations": Organization.objects.filter(is_active=True).count(),
        "districts": District.objects.count(),
        "repeaters": Repeater.objects.filter(is_active=True).count(),
        "repeaters_on_map": Repeater.objects.filter(is_active=True, location__isnull=False).count(),
        "reasons": DispositionReason.objects.filter(is_active=True).count(),
        "checklists": ChecklistTemplate.objects.count(),
        "net_types": NetType.objects.filter(is_active=True).count(),
        "callsign_lists": CallsignAuthority.objects.count(),
    }
    from apps.accounts.approval import NET_CONTROL_ROLE
    from apps.accounts.models import User

    holders = (
        User.objects.filter(groups__name=NET_CONTROL_ROLE)
        .order_by("callsign", "username")
        .distinct()
    )
    managers = (
        User.objects.filter(groups__name="net_manager").order_by("callsign", "username").distinct()
    )
    return render(
        request,
        "console/nets.html",
        {"form": form, "counts": counts, "holders": holders, "managers": managers},
    )


@staff_member_required
@require_POST
def nets_manager(request):
    """Config → Nets: give the Net Manager role (by callsign, username or email) or take it
    away (owner decision 2026-12-08: keeps net schedules, and is net control too)."""
    from django.db.models import Q

    from apps.accounts import approval
    from apps.accounts.models import User

    back = redirect(reverse("console:nets") + "#managers")
    if request.POST.get("remove", "").isdigit():
        user = get_object_or_404(User, pk=int(request.POST["remove"]))
        approval.set_net_manager(user, request.user, False)
        messages.success(
            request, f"{user.get_full_name() or user.username} is no longer a Net Manager."
        )
        return back
    who = request.POST.get("who", "").strip()
    found = (
        User.objects.filter(approval_status=User.Approval.APPROVED, is_active=True)
        .filter(Q(callsign__iexact=who) | Q(username__iexact=who) | Q(email__iexact=who))
        .distinct()
        if who
        else User.objects.none()
    )
    if len(found) != 1:
        messages.error(
            request,
            f"No approved account matches “{who}”." if not found
            else f"More than one account matches “{who}”.",
        )  # fmt: skip
        return back
    approval.set_net_manager(found[0], request.user, True)
    messages.success(request, f"{found[0].get_full_name() or found[0].username} is a Net Manager.")
    return back


@staff_member_required
def reports_page(request):
    """Config → Reports: geocoder order and default time zone for storm reports."""
    from apps.reports import config
    from apps.reports.models import SpotterReport

    from .forms import ReportSettingsForm

    if request.method == "POST":
        form = ReportSettingsForm(request.POST)
        if form.is_valid():
            config.save(
                form.cleaned_data["geocoders"],
                form.cleaned_data["default_tz"],
                request.user,
                **{  # left out of the POST: keep what's set
                    k: form.cleaned_data[k]
                    for k in (
                        "edit_minutes",
                        "edit_after_disposition",
                        "lookups_per_minute",
                        "reports_per_hour",
                    )  # fmt: skip
                    if form.cleaned_data[k] not in (None, "")
                },
            )
            messages.success(request, "Report settings saved.")
            return redirect("console:reports")
    else:
        form = ReportSettingsForm(initial=config.get())
    week = timezone.now() - timedelta(days=7)
    typed = SpotterReport.objects.filter(
        created_at__gte=week, location_mode__in=["cross_streets", "landmark"]
    )
    stats = {
        "found": typed.filter(geocode_status="found").count(),
        "not_found": typed.filter(geocode_status="not_found").count(),
        "pending": typed.filter(geocode_status="pending").count(),
    }
    from apps.core import zipcodes

    return render(
        request, "console/reports.html",
        {"form": form, "stats": stats, "zips": zipcodes.status()},
    )  # fmt: skip


@staff_member_required
@require_POST
def zip_load(request):
    """FR-86: (re)load the Census ZIP code centres in the background."""
    from apps.core.tasks import load_zip_centroids

    load_zip_centroids.delay()
    messages.success(
        request, "Loading ZIP code centres in the background; reload this page in a minute."
    )
    return redirect(reverse("console:reports") + "#zip-centres")


@staff_member_required
def photos_page(request):
    """Config → Photos: storage (disk or S3), processing, photo links, share links."""
    from django.db.models import Sum

    from apps.reports import photo_config, photos
    from apps.reports.models import ReportPhoto

    from .forms import PhotoSettingsForm

    cfg = photo_config.get()
    has_secret = bool(cfg["s3_secret_encrypted"])
    if request.method == "POST":
        form = PhotoSettingsForm(request.POST, has_secret=has_secret)
        if form.is_valid():
            data = dict(form.cleaned_data)
            secret = data.pop("s3_secret") or None
            photo_config.save(by=request.user, s3_secret=secret, **data)
            messages.success(request, "Photo settings saved.")
            if data["storage"] == "s3":
                problem = photos.check_storage("s3")
                if problem:
                    messages.error(request, f"S3 storage check failed: {problem}")
                else:
                    messages.success(request, "S3 storage check passed (wrote, read and deleted).")
            return redirect("console:photos")
    else:
        form = PhotoSettingsForm(initial=cfg, has_secret=has_secret)
    usage = (
        ReportPhoto.objects.exclude(file_name="")
        .values("storage")
        .annotate(n=Count("id"), size=Sum("size_bytes"))
        .order_by("storage")
    )
    stats = ReportPhoto.objects.aggregate(
        links=Count("id", filter=Q(kind="link")),
        hidden=Count("id", filter=Q(hidden_at__isnull=False)),
        failed=Count("id", filter=Q(fetch_status="failed")),
    )
    return render(
        request,
        "console/photos.html",
        {"form": form, "usage": usage, "stats": stats, "has_secret": has_secret},
    )


@staff_member_required
@require_POST
def photos_check(request):
    from apps.reports import photo_config, photos

    name = photo_config.get()["storage"]
    problem = photos.check_storage(name)
    if problem:
        messages.error(request, f"Storage check failed ({name}): {problem}")
    else:
        messages.success(request, f"Storage check passed ({name}): wrote, read and deleted a file.")
    return redirect("console:photos")


# --- Map layers: drawing order -----------------------------------------------------------------


@staff_member_required
def map_layers_page(request):
    """Saves Config → Map → Map layers: the site's default drawing order (top first)."""
    from apps.core import layer_order

    if request.method == "POST":
        if request.POST.get("reset"):
            layer_order.reset(request.user)
            messages.success(request, "Back to the built-in order.")
        else:
            layer_order.save(request.POST.getlist("order"), request.user)
            messages.success(
                request,
                "Layer order saved. Viewers who haven't reordered their own see it next load.",
            )
    return _map_section("map-layers")


# --- Config → Site settings (apps.core.conf) -----------------------------------------------


def _site_settings_context():
    from apps.core import conf

    rows = conf.current()
    groups = []
    for group in conf.GROUPS:
        items = [
            {
                "s": s,
                "value": value,
                "text": "" if s.secret else conf.show(s, value),
                "source": source,
                "has_secret": bool(value) if s.secret else False,
                "env_set": conf.env_value(s) is not None,
            }
            for s, value, source in rows
            if s.group == group
        ]
        groups.append({"name": group, "slug": f"g{conf.GROUPS.index(group)}", "items": items})
    return {"groups": groups, "bootstrap": conf.BOOTSTRAP_ONLY}


@staff_member_required
def site_settings_page(request):
    """Settings that replace env variables (owner request 2026-12-27). Superusers only: they
    include the site's security settings."""
    from django.core.exceptions import PermissionDenied
    from django.http.request import validate_host

    from apps.core import conf

    if not request.user.is_superuser:
        raise PermissionDenied
    if request.method == "POST":
        group = request.POST.get("group", "")
        current = {s.name: (value, source) for s, value, source in conf.current()}
        changed, errors = [], []
        for s in conf.SETTINGS:
            if s.group != group:
                continue
            if request.POST.get(f"reset_{s.name}"):
                if current[s.name][1] == "database":
                    conf.unset(s.name, request.user)
                    changed.append(s.label)
                continue
            if f"v_{s.name}" not in request.POST and s.kind != "bool":
                continue
            if s.kind == "bool":
                raw = "yes" if request.POST.get(f"v_{s.name}") else "no"
            else:
                raw = request.POST.get(f"v_{s.name}", "")
            if s.secret and raw == "":
                continue  # blank: keep the stored secret
            try:
                value = conf.parse(s, raw)
            except conf.InvalidValue as exc:
                errors.append(str(exc))
                continue
            if value == current[s.name][0] and not s.secret:
                continue  # unchanged: an env value stays the env file's
            if s.name == "ALLOWED_HOSTS" and not validate_host(request.get_host(), value):
                errors.append(
                    f"Allowed host names must include {request.get_host().split(':')[0]}, "
                    "the address you're using now, or this page would lock you out."
                )
                continue
            conf.save(s.name, value, request.user)
            changed.append(s.label)
        for error in errors:
            messages.error(request, error)
        if changed:
            messages.success(
                request, f"Saved: {', '.join(changed)}. Every service applies it within seconds."
            )
        elif not errors:
            messages.info(request, "Nothing changed.")
        return redirect(reverse("console:site-settings") + f"#{request.POST.get('anchor', '')}")
    return render(request, "console/site_settings.html", _site_settings_context())
