from django.conf import settings


def service(request):
    return {"service_role": settings.SERVICE_ROLE}


def pending_accounts(request):
    """Waiting account requests, for the admin service's Accounts tab badge (staff only)."""
    if settings.SERVICE_ROLE != "admin":
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not user.is_staff:
        return {}
    from apps.accounts.approval import pending_count

    return {"pending_accounts": pending_count()}


def active_net(request):
    """The active net, for the top bar's Net link and the home banner (public site, signed
    in and approved only)."""
    if settings.SERVICE_ROLE == "admin":
        return {}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not getattr(user, "is_approved", False):
        return {}
    # The report log (FR-81): public safety, net control, administrators, acting NCS,
    # moderators.
    from apps.accounts.callsigns import keeps_any
    from apps.nets.models import Net
    from apps.reports.access import can_see_log

    base = {
        "show_net_link": True,
        "show_report_log": can_see_log(user),
        # Callsign trustees and backup trustees (owner request 2026-12-08).
        "show_authorizations": keeps_any(user),
    }
    from apps.reports import moderation

    if moderation.can_moderate(user):  # FR-107: the Moderation tab, with open flags
        base.update(show_moderation=True, open_flags=moderation.open_flag_count())
    net = Net.objects.filter(status__in=Net.OPEN).first()
    if net is None:
        return base
    shift = net.current_shift()
    return {**base, "active_net": net, "active_ncs": shift.callsign if shift else ""}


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
