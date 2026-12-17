"""Config → People → Distress calls (FR-163 to FR-166): the settings, open calls (an
administrator can close one, with a reason, e.g. when the person's phone died) and the
record of past ones."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from . import distress
from .models import DistressCall


def _back(anchor=""):
    return redirect(reverse("console:distress") + (f"#{anchor}" if anchor else ""))


@staff_member_required
@require_GET
def page(request):
    calls = DistressCall.objects.select_related("user", "cancelled_by")
    return render(
        request,
        "console/distress.html",
        {
            "open_calls": calls.filter(cancelled_at__isnull=True),
            "past_calls": calls.filter(cancelled_at__isnull=False)[:200],
            "settings": distress.get(),
            "visibility": distress.VISIBILITY_CHOICES,
            "update_minutes": distress.UPDATE_MINUTES,
            "update_metres": distress.UPDATE_METRES,
        },
    )


@staff_member_required
@require_POST
def settings_save(request):
    from apps.core.crypto import encrypt

    def _int(name):
        try:
            return int(request.POST.get(name, ""))
        except ValueError:
            return -1

    changes = {
        "enabled": bool(request.POST.get("enabled")),
        "visibility": request.POST.get("visibility", ""),
        "slack_channel": request.POST.get("slack_channel", ""),
        "update_minutes": _int("update_minutes"),
        "update_metres": _int("update_metres"),
    }
    webhook = request.POST.get("webhook", "").strip()
    if request.POST.get("webhook_clear"):
        changes["webhook_encrypted"] = ""
    elif webhook:
        if not webhook.startswith("https://hooks.slack.com/"):
            messages.error(request, "A Slack webhook URL starts with https://hooks.slack.com/.")
            return _back("settings")
        changes["webhook_encrypted"] = encrypt(webhook)
    distress.save(by=request.user, **changes)
    messages.success(request, "Distress call settings saved.")
    return _back("settings")


@staff_member_required
@require_POST
def close(request, pk):
    call = DistressCall.objects.filter(pk=pk, cancelled_at__isnull=True).first()
    if call is None:
        raise Http404
    try:
        distress.cancel(call, request.user, request.POST.get("reason", ""))
        messages.success(request, f"Closed {call.get_kind_display()} from {call.user}.")
    except distress.DistressProblem as exc:
        messages.error(request, str(exc))
    return _back("open")
