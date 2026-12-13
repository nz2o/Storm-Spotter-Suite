"""Statistics pages (FR-69, FR-70, FR-75): user activity for administrators, and net
statistics for administrators and Net Managers. Each exports CSV."""

from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render

from apps.nets import access as net_access
from apps.reports.config import user_time_zone

from . import activity, nets
from .period import Period


def can_see_activity(user):
    return net_access.can_view(user) and net_access.is_admin(user)


def can_see_nets(user):
    return net_access.can_view(user) and (net_access.is_admin(user) or net_access.is_manager(user))


def can_see_any(user):
    return can_see_nets(user)  # administrators see both; Net Managers the net statistics


def _period(request):
    return Period.from_query(request.GET, user_time_zone(request.user))


def _csv(text, name):
    response = HttpResponse(text, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response


def index(request):
    if can_see_activity(request.user):
        return redirect("stats-activity")
    if can_see_nets(request.user):
        return redirect("stats-nets")
    return HttpResponseForbidden("Statistics are for administrators and Net Managers.")


def activity_page(request):
    if not can_see_activity(request.user):
        return HttpResponseForbidden("User activity is for administrators.")
    period = _period(request)
    rows = activity.rows(period)
    return render(
        request,
        "stats/activity.html",
        {"period": period, "rows": rows, "totals": activity.totals(rows), "tab": "activity",
         "show_nets": can_see_nets(request.user)},
    )  # fmt: skip


def activity_csv(request):
    if not can_see_activity(request.user):
        return HttpResponseForbidden("User activity is for administrators.")
    period = _period(request)
    return _csv(activity.to_csv(activity.rows(period), period), period.filename("user-activity"))


def nets_page(request):
    if not can_see_nets(request.user):
        return HttpResponseForbidden("Net statistics are for administrators and Net Managers.")
    period = _period(request)
    rows = nets.rows(period)
    return render(
        request,
        "stats/nets.html",
        {"period": period, "rows": rows, "summary": nets.summary(rows, period), "tab": "nets",
         "show_activity": can_see_activity(request.user)},
    )  # fmt: skip


def nets_csv(request):
    if not can_see_nets(request.user):
        return HttpResponseForbidden("Net statistics are for administrators and Net Managers.")
    period = _period(request)
    return _csv(nets.to_csv(nets.rows(period), period), period.filename("nets"))
