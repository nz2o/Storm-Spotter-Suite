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
