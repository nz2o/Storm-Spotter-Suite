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
    from apps.nets.models import Net

    net = Net.objects.filter(status=Net.Status.ACTIVE).first()
    if net is None:
        return {"show_net_link": True}
    shift = net.current_shift()
    return {"show_net_link": True, "active_net": net, "active_ncs": shift.callsign if shift else ""}
