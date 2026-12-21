"""Profile → API keys (FR-123): a Developer (or an administrator) makes, sees and revokes
their own keys; and the API's documentation page."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import config, keys
from .models import SCOPES, ApiKey

SHOWN_KEY = "api_new_key"


@never_cache
@login_required
def page(request):
    cfg = config.get()
    problem = keys.why_not(request.user, cfg)
    mine = ApiKey.objects.filter(user=request.user)
    if problem and not mine.exists():
        return render(request, "api/keys.html", {"problem": problem}, status=403)
    # The key just made: shown once, then gone from the session.
    new_key = request.session.pop(SHOWN_KEY, None)
    return render(
        request,
        "api/keys.html",
        {
            "problem": problem,
            "keys": mine.select_related("revoked_by"),
            "new_key": new_key,
            "scopes": list(SCOPES.items()),
            "expiry": config.expiry_choices(cfg),
            "cfg": cfg,
            "base": request.build_absolute_uri(reverse("api-index")),
        },
    )


@login_required
@require_POST
def create(request):
    try:
        days = int(request.POST.get("days", "0"))
    except ValueError:
        days = -1
    try:
        row, key = keys.create(
            request.user, request.POST.get("name", ""), request.POST.getlist("scopes"), days
        )
    except keys.ApiKeyProblem as exc:
        messages.error(request, str(exc))
        return redirect("api-keys")
    request.session[SHOWN_KEY] = {"name": row.name, "key": key}
    return redirect("api-keys")


@login_required
@require_POST
def revoke(request, pk):
    key = get_object_or_404(ApiKey, pk=pk, user=request.user)
    keys.revoke(key, request.user)
    messages.success(request, f"Revoked “{key.name}”: it no longer works.")
    return redirect("api-keys")


def docs(request):
    """How to use the API (public, like any documentation; the data needs a key)."""
    cfg = config.get()
    return render(
        request,
        "api/docs.html",
        {
            "cfg": cfg,
            "base": request.build_absolute_uri(reverse("api-index")),
            "can_use": request.user.is_authenticated and keys.may_use(request.user, cfg),
        },
    )
