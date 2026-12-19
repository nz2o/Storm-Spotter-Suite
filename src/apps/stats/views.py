"""Statistics pages (FR-69 to FR-75). Who sees which tab (owner request 2026-12-18):
- public (anyone, signed in or not): Nets, Alert relay, Licences;
- moderators, Net control (and Net Managers) and administrators: User activity and
  Spotter training;
- moderators and administrators: Moderation.
Suspended people see none. Each exports CSV."""

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.nets import access as net_access
from apps.reports.config import user_time_zone

from . import activity, moderation, nets, relay, training
from .period import Period


def _public(user):
    """Anyone, signed in or not, except a suspended or unapproved account."""
    return user is None or not user.is_authenticated or net_access.can_view(user)


def _moderator(user):
    from apps.accounts.suspension import is_moderator

    return is_moderator(user)


def can_see_activity(user):
    """User activity: moderators, Net control (and Net Managers) and administrators."""
    return net_access.can_view(user) and (
        net_access.has_role(user) or _moderator(user) or net_access.is_admin(user)
    )


can_see_training = can_see_activity  # the same people


def can_change_training(user):
    return net_access.can_view(user) and net_access.is_admin(user)


def can_see_nets(user):
    return _public(user)


def can_see_relay(user):
    return _public(user)


def can_see_moderation(user):
    from apps.reports.moderation import can_moderate

    return net_access.can_view(user) and (net_access.is_admin(user) or can_moderate(user))


def can_see_licences(user):
    """Licence counts: public (FCC data), while the FCC ULS data is on."""
    from apps.uls import config as uls_config

    return _public(user) and bool(uls_config.services())


def can_see_any(user):
    return any(ok for *_, ok in _all_tabs(user))


def _all_tabs(user):
    return [
        ("activity", "User activity", "stats-activity", can_see_activity(user)),
        ("nets", "Nets", "stats-nets", can_see_nets(user)),
        ("relay", "Alert relay", "stats-relay", can_see_relay(user)),
        ("moderation", "Moderation", "stats-moderation", can_see_moderation(user)),
        ("training", "Spotter training", "stats-training", can_see_training(user)),
        ("licences", "Licences", "stats-licences", can_see_licences(user)),
    ]


def _tabs(user):
    """The tabs this person can open, in order: (key, label, url name)."""
    return [(key, label, name) for key, label, name, ok in _all_tabs(user) if ok]


def _context(request, tab, **extra):
    return {
        "tab": tab,
        "tabs": _tabs(request.user),
        "csv_url": reverse(f"stats-{tab}-csv"),
        **extra,
    }


def _period(request):
    return Period.from_query(request.GET, user_time_zone(request.user))


def _csv(text, name):
    response = HttpResponse(text, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response


def index(request):
    tabs = _tabs(request.user)
    if tabs:
        return redirect(tabs[0][2])
    return HttpResponseForbidden("Statistics aren't available to you.")


def activity_page(request):
    if not can_see_activity(request.user):
        return HttpResponseForbidden(
            "User activity is for moderators, Net control and administrators."
        )
    period = _period(request)
    rows = activity.rows(period)
    return render(
        request,
        "stats/activity.html",
        _context(request, "activity", period=period, rows=rows, totals=activity.totals(rows)),
    )


def activity_csv(request):
    if not can_see_activity(request.user):
        return HttpResponseForbidden(
            "User activity is for moderators, Net control and administrators."
        )
    period = _period(request)
    return _csv(activity.to_csv(activity.rows(period), period), period.filename("user-activity"))


def nets_page(request):
    if not can_see_nets(request.user):
        return HttpResponseForbidden("Net statistics aren't available to you.")
    period = _period(request)
    rows = nets.rows(period)
    return render(
        request,
        "stats/nets.html",
        _context(request, "nets", period=period, rows=rows, summary=nets.summary(rows, period)),
    )


def nets_csv(request):
    if not can_see_nets(request.user):
        return HttpResponseForbidden("Net statistics aren't available to you.")
    period = _period(request)
    return _csv(nets.to_csv(nets.rows(period), period), period.filename("nets"))


def relay_page(request):
    if not can_see_relay(request.user):
        return HttpResponseForbidden("The alert relay report isn't available to you.")
    period = _period(request)
    rows = relay.posts(period)
    return render(
        request,
        "stats/relay.html",
        _context(request, "relay", period=period, summary=relay.summary(rows),
                 actions=relay.ACTIONS),
    )  # fmt: skip


def relay_csv(request):
    if not can_see_relay(request.user):
        return HttpResponseForbidden("The alert relay report isn't available to you.")
    period = _period(request)
    return _csv(relay.to_csv(relay.posts(period), period), period.filename("alert-relay"))


def moderation_page(request):
    if not can_see_moderation(request.user):
        return HttpResponseForbidden("The moderation report is for administrators and moderators.")
    period = _period(request)
    rows = moderation.rows(period)
    return render(
        request,
        "stats/moderation.html",
        _context(request, "moderation", period=period, queue=moderation.queue(),
                 summary=moderation.summary(rows, period)),
    )  # fmt: skip


def moderation_csv(request):
    if not can_see_moderation(request.user):
        return HttpResponseForbidden("The moderation report is for administrators and moderators.")
    period = _period(request)
    return _csv(moderation.to_csv(moderation.rows(period), period), period.filename("moderation"))


def _training_status(request):
    wanted = request.GET.get("status", "")
    return wanted if wanted in dict(training.STATUSES) else ""


def training_page(request):
    if not can_see_training(request.user):
        return HttpResponseForbidden(
            "Spotter training is for moderators, Net control and administrators."
        )
    cfg = training.get()
    status = _training_status(request)
    every = training.rows(cfg)
    rows = [r for r in every if r["status"] == status] if status else every
    return render(
        request,
        "stats/training.html",
        _context(request, "training", rows=rows, counts=training.counts(every), cfg=cfg,
                 status=status, statuses=training.STATUSES, years=training.YEAR_CHOICES,
                 soon=training.SOON_CHOICES, zone=user_time_zone(request.user),
                 can_change=can_change_training(request.user)),
    )  # fmt: skip


def training_csv(request):
    if not can_see_training(request.user):
        return HttpResponseForbidden(
            "Spotter training is for moderators, Net control and administrators."
        )
    rows = training.rows(status=_training_status(request))
    response = _csv(training.to_csv(rows, user_time_zone(request.user)), "spotter-training.csv")
    return response


@require_POST
def training_settings(request):
    if not can_change_training(request.user):
        return HttpResponseForbidden("Only administrators change this.")

    def _int(name):
        try:
            return int(request.POST.get(name, ""))
        except ValueError:
            return -1

    training.save(by=request.user, valid_years=_int("valid_years"), soon_days=_int("soon_days"))
    messages.success(request, "Spotter training settings saved.")
    return redirect("stats-training")


def _licence_query(request):
    from apps.nets.models import Organization
    from apps.uls import config as uls_config

    by = "district" if request.GET.get("by") == "district" else "county"
    state = request.GET.get("state", "").upper()[:2]
    if state not in dict(uls_config.US_STATES):
        state = ""
    org = None
    if request.GET.get("org", "").isdigit():
        org = Organization.objects.filter(pk=int(request.GET["org"]), is_active=True).first()
    return by, state, org


def licences_page(request):
    """Active amateur and GMRS licences by county and by district (owner request 2026-12-18)."""
    if not can_see_licences(request.user):
        return HttpResponseForbidden("Licence counts aren't available to you.")
    from apps.nets.models import Organization
    from apps.uls import boundaries, counts
    from apps.uls import config as uls_config

    cfg = uls_config.get()
    by, state, org = _licence_query(request)
    rows = counts.by_county(state) if by == "county" else []
    groups = counts.by_district(org) if by == "district" else []
    placed, held = counts.coverage(state if by == "county" else "")
    services = uls_config.services(cfg)
    admin_url = ""
    if net_access.is_admin(request.user) and settings.ADMIN_BASE_URL:
        admin_url = f"{settings.ADMIN_BASE_URL}/config/uls/#layer"
    return render(request, "stats/licences.html", _context(
        request, "licences", by=by, state=state, org=org, rows=rows, groups=groups,
        totals={k: sum(r[k] for r in rows) for k in ("amateur", "gmrs", "total")},
        placed=placed, held=held, boundaries=boundaries.loaded()["county"],
        amateur="amateur" in services, gmrs="gmrs" in services, admin_url=admin_url,
        organizations=Organization.objects.filter(is_active=True, districts__is_active=True)
        .distinct().order_by("name"),
        state_options=[
            (code, name) for code, name in uls_config.US_STATES
            if cfg["geocode_all"] or code in cfg["states"]
        ],
    ))  # fmt: skip


def licences_csv(request):
    if not can_see_licences(request.user):
        return HttpResponseForbidden("Licence counts aren't available to you.")
    from django.utils import timezone

    from apps.uls import counts

    by, state, org = _licence_query(request)
    stamp = timezone.localdate().isoformat()
    name = f"licences-by-{by}{'-' + state if state else ''}-{stamp}.csv"
    return _csv(counts.to_csv(by, state, org), name)
