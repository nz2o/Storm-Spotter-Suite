from django.conf import settings


def service(request):
    out = {"service_role": settings.SERVICE_ROLE}
    # The admin panel link in the user menu, for people who can use it (staff:
    # administrators), on the public site; needs ADMIN_BASE_URL (owner request 2026-12-16).
    user = getattr(request, "user", None)
    if (
        settings.SERVICE_ROLE != "admin"
        and settings.ADMIN_BASE_URL
        and user is not None
        and user.is_authenticated
        and user.is_active
        and user.is_staff
    ):
        out["admin_panel_url"] = settings.ADMIN_BASE_URL + "/config/"
    return out


def pending_accounts(request):
    """Waiting account requests, for the admin service's Accounts tab badge (staff only)."""
    if settings.SERVICE_ROLE != "admin":
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not user.is_staff:
        return {}
    from apps.accounts.approval import pending_count
    from apps.accounts.models import DistressCall
    from apps.placefiles.lists import waiting_count
    from apps.uls.problems import count_cached as uls_problem_count

    return {
        "pending_accounts": pending_count(),
        "place_lists_waiting": waiting_count(),
        "distress_open_count": DistressCall.objects.filter(cancelled_at__isnull=True).count(),
        "uls_problems": uls_problem_count(),
    }


def active_net(request):
    """The open nets, for the top bar's Net link and the home page's Net log pane (public
    site, signed in and approved only)."""
    if settings.SERVICE_ROLE == "admin":
        return {}
    user = getattr(request, "user", None)
    from apps.stats import views as stats_views

    if user is None or not user.is_authenticated or not getattr(user, "is_approved", False):
        # Statistics has public tabs (owner request 2026-12-18): shown signed out too.
        return {"show_stats": stats_views.can_see_any(user)}
    # The report log (FR-81): public safety, net control, administrators, acting NCS,
    # moderators.
    from apps.accounts.callsigns import keeps_any
    from apps.nets.models import Net
    from apps.reports.access import can_see_log

    base = {
        "show_net_link": True,
        "show_report_log": can_see_log(user),
        "show_stats": stats_views.can_see_any(user),
        # Callsign trustees and backup trustees (owner request 2026-12-08).
        "show_authorizations": keeps_any(user),
        "show_aprs_messages": _aprs_messages(user),
    }
    from apps.reports import moderation

    if moderation.can_moderate(user):  # FR-107: the Moderation tab, with open flags
        base.update(show_moderation=True, open_flags=moderation.open_flag_count())
    nets = list(
        Net.objects.filter(status__in=Net.OPEN)
        .select_related("organization")
        .order_by("-activated_at")
    )
    if not nets:
        return base
    for net in nets:
        shift = net.current_shift()
        net.ncs_shift = shift
        net.ncs_call = shift.callsign if shift else ""
    # Several can be open, one per organization (owner request 2026-12-10). The top bar's
    # link goes to the net when there's one, else to the Nets page; it shows the liveliest.
    statuses = {n.status for n in nets}
    status = next(s for s in ("active", "standby", "waiting") if s in statuses)
    sig = ",".join(f"{n.pk}:{n.status}:{n.ncs_call}" for n in sorted(nets, key=lambda n: n.pk))
    one = nets[0] if len(nets) == 1 else None
    return {
        **base, "open_nets": nets, "nets_status": status, "nets_sig": sig,
        "active_net": one, "active_ncs": one.ncs_call if one else "",
    }  # fmt: skip


def user_prefs(request):
    """Display settings kept with the account (FR-84), for static/js/prefs.js."""
    if settings.SERVICE_ROLE == "admin":
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    from django.urls import reverse

    from apps.accounts import prefs

    return {"user_prefs": {**prefs.for_user(user), "url": reverse("account_prefs")}}


def _aprs_messages(user):
    """The top bar's APRS messages link: when there's a list for this person (FR-175 to 177)."""
    from apps.aprs.views import message_tabs

    return bool(message_tabs(user))


def distress(request):
    """The top bar's distress button (FR-163) and the person's open call, if any (public
    site, signed in and approved)."""
    if settings.SERVICE_ROLE == "admin":
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    from apps.accounts import distress as d

    if not d.can_raise(user):
        return {}
    return {"distress_on": True, "distress_open": d.open_call(user), "distress_texts": d.TEXTS}
