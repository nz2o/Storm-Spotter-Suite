"""Config → People → API (FR-123, FR-124): turn the API off or limit it to administrators,
set the rate limits, and see and revoke anyone's keys."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import config, keys
from .models import ApiKey


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@staff_member_required
@require_GET
def page(request):
    from apps.accounts.approval import DEVELOPER_ROLE
    from apps.accounts.models import User

    cfg = config.get()
    now = timezone.now()
    rows = list(ApiKey.objects.select_related("user", "revoked_by")[:500])
    for k in rows:
        k.works = (
            k.revoked_at is None
            and not (k.expires_at and k.expires_at <= now)
            and keys.may_use(k.user, cfg)
        )
    return render(
        request,
        "console/api.html",
        {
            "cfg": cfg,
            "modes": list(config.MODES.items()),
            "expiry_days": [(d, f"{d} days" if d else "No limit") for d in config.EXPIRY_DAYS],
            "keys": rows,
            "developers": User.objects.filter(groups__name=DEVELOPER_ROLE, is_active=True).order_by(
                "first_name", "last_name"
            ),
            "public_base": request.build_absolute_uri("/").rstrip("/"),
        },
    )


@staff_member_required
@require_POST
def save(request):
    post = request.POST
    config.save(
        {
            "mode": post.get("mode", ""),
            "per_minute": _int(post.get("per_minute"), config.DEFAULTS["per_minute"]),
            "per_day": _int(post.get("per_day"), config.DEFAULTS["per_day"]),
            "max_keys": _int(post.get("max_keys"), config.DEFAULTS["max_keys"]),
            "max_days": _int(post.get("max_days"), 0),
            "key_in_url": post.get("key_in_url") == "on",
        },
        by=request.user,
    )
    messages.success(request, "API settings saved.")
    return redirect(reverse("console:api") + "#settings")


@staff_member_required
@require_POST
def revoke(request, pk):
    key = get_object_or_404(ApiKey.objects.select_related("user"), pk=pk)
    keys.revoke(key, request.user)
    messages.success(request, f"Revoked “{key.name}” ({key.user}).")
    return redirect(reverse("console:api") + "#keys")
