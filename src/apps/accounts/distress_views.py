"""Distress calls from the top bar (FR-163 to FR-166), and the map's markers (FR-164)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_GET, require_POST

from . import distress
from .distress import DistressProblem


def _back(request):
    from .views import _safe_next

    return redirect(_safe_next(request, "/"))


@login_required
@require_POST
def raise_call(request):
    try:
        call = distress.raise_call(
            request.user, request.POST.get("distress_kind", ""), request.POST.get("reason", "")
        )
    except DistressProblem as exc:
        messages.error(request, str(exc))
        return _back(request)
    messages.warning(
        request,
        f"{call.get_kind_display()} raised. You're on the map for the people who can help, "
        "and it's been posted for them. If life is at risk, call 911.",
    )
    return _back(request)


@login_required
@require_POST
def update(request):
    call = distress.open_call(request.user)
    if call is None:
        raise Http404
    try:
        distress.add_update(call, request.user, request.POST.get("text", ""))
        messages.success(request, "Update sent.")
    except DistressProblem as exc:
        messages.error(request, str(exc))
    return _back(request)


@login_required
@require_POST
def cancel(request):
    call = distress.open_call(request.user)
    if call is None:
        raise Http404
    try:
        distress.cancel(call, request.user, request.POST.get("reason", ""))
        messages.success(request, f"{call.get_kind_display()} closed. Glad you're OK.")
    except DistressProblem as exc:
        messages.error(request, str(exc))
    return _back(request)


@require_GET
def map_distress(request):
    if not request.user.is_authenticated:
        return JsonResponse({"type": "FeatureCollection", "features": []})
    response = JsonResponse(distress.features(request.user))
    response["Cache-Control"] = "private, no-store"
    return response
