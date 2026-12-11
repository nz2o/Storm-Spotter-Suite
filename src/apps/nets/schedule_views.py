"""Nets → Schedule (owner request 2026-12-08): scheduled and recurring nets, kept by
administrators and Net Managers (or the Net control role while there are no Net Managers)."""

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import access, schedules
from .forms import ScheduleForm
from .models import NetSchedule


def _allowed(request):
    if not access.can_schedule(request.user):
        return HttpResponseForbidden(
            "Net schedules are kept by administrators and Net Managers (or the Net control "
            "role when there are no Net Managers)."
        )
    return None


@never_cache
@login_required
def page(request):
    blocked = _allowed(request)
    if blocked:
        return blocked
    rows = list(NetSchedule.objects.select_related("net_type", "ncs", "remind_stream"))
    for s in rows:
        s.summary = schedules.describe(s)
        s.next_at = schedules.next_occurrence(s) if s.is_active else None
    rows.sort(key=lambda s: (not s.is_active, s.next_at is None, s.next_at or 0, s.name))
    return render(request, "nets/schedules.html", {"rows": rows})


@never_cache
@login_required
def edit(request, pk=None):
    blocked = _allowed(request)
    if blocked:
        return blocked
    schedule = get_object_or_404(NetSchedule, pk=pk) if pk else None
    if request.method == "POST":
        form = ScheduleForm(request.POST, instance=schedule)
        if form.is_valid():
            row = form.save(commit=False)
            if row.pk is None:
                row.created_by = request.user
            row.modified_by = request.user
            row.save()
            form.save_m2m()
            messages.success(request, f"{row.name}: {schedules.describe(row)}.")
            return redirect("net-schedules")
    else:
        from apps.reports import config

        initial = {} if schedule else {"time_zone": config.get()["default_tz"]}
        form = ScheduleForm(instance=schedule, initial=initial)
    return render(request, "nets/schedule_form.html", {"form": form, "schedule": schedule})


@login_required
@require_POST
def delete(request, pk):
    blocked = _allowed(request)
    if blocked:
        return blocked
    schedule = get_object_or_404(NetSchedule, pk=pk)
    name = schedule.name
    schedule.delete()
    messages.success(request, f"{name} removed from the schedule. Past nets are kept.")
    return redirect("net-schedules")


@login_required
@require_POST
def cancel(request, pk):
    """Cancel one coming occurrence (or restore it): schedule keepers and its planned NCS."""
    from datetime import datetime

    from . import notify

    schedule = get_object_or_404(NetSchedule, pk=pk)
    if not (access.can_schedule(request.user) or schedule.ncs_id == request.user.pk):
        return HttpResponseForbidden("Only the planned NCS and schedule keepers can cancel it.")
    try:
        at = datetime.fromisoformat(request.POST.get("at", ""))
    except ValueError:
        return redirect("nets")
    if at.tzinfo is None or at not in schedules.occurrences(
        schedule, at, at + timedelta(seconds=1)
    ):
        messages.error(request, "That isn't one of this schedule's nets.")
        return redirect("nets")
    restore = request.POST.get("restore") == "1"
    if schedules.cancel_occurrence(schedule, at, cancel=not restore):
        local = at.astimezone(schedules._zone(schedule))
        when = f"{local:%a %m-%d %H:%M %Z}"
        if restore:
            messages.success(request, f"{schedule.name} on {when} is back on.")
            notify.queue_schedule(schedule, at, "restored")
        else:
            messages.success(request, f"{schedule.name} on {when} cancelled.")
            notify.queue_schedule(schedule, at, "cancelled")
    return redirect("nets")
