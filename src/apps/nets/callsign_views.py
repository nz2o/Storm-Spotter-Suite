"""Authorizations (owner decisions 2026-12-08): who may operate as a club or office
callsign, and when. Administrators see and edit every list, add callsigns and set trustees;
a callsign's trustee edits its list and names backup trustees, who edit the list too. The
top bar's Authorizations tab shows for trustees and backup trustees. Data admin has the
same lists."""

from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts import callsigns
from apps.accounts.models import CallsignAuthority, CallsignAuthorization

from . import access


def _date(value):
    try:
        return date.fromisoformat((value or "").strip()) if (value or "").strip() else None
    except ValueError:
        raise ValueError(f"“{value}” isn't a date.") from None


def _back(authority=None):
    url = reverse("net-callsigns")
    return redirect(f"{url}#cs-{authority.pk}" if authority else url)


@never_cache
@login_required
def page(request):
    if not access.can_view(request.user):
        return redirect("account_pending")
    admin = access.is_admin(request.user)
    lists = list(
        callsigns.managed_by(request.user).prefetch_related("entries__user", "backup_trustees")
    )
    if not lists and not admin:
        return HttpResponseForbidden("Only administrators and callsign trustees keep these lists.")
    today = timezone.localdate()
    for authority in lists:
        authority.can_delegate = admin or authority.trustee_id == request.user.pk
        authority.backups = list(authority.backup_trustees.all())
        authority.rows = sorted(
            authority.entries.all(), key=lambda e: (e.starts_on, e.pk), reverse=True
        )
        for row in authority.rows:
            row.is_current = row.current(today)
            row.is_past = row.ends_on is not None and row.ends_on < today
    return render(
        request,
        "nets/callsigns.html",
        {
            "lists": lists,
            "admin": admin,
            "modes": CallsignAuthority.Mode.choices,
            "today": today,
        },
    )


def _managed(request, pk):
    authority = get_object_or_404(CallsignAuthority, pk=pk)
    if not callsigns.managed_by(request.user).filter(pk=pk).exists():
        return None
    return authority


@login_required
@require_POST
def add(request):
    if not access.is_admin(request.user):
        return HttpResponseForbidden("Only administrators add callsigns.")
    try:
        trustee_who = request.POST.get("trustee", "").strip()
        trustee = callsigns.find_user(trustee_who) if trustee_who else None
        authority = callsigns.add_authority(
            request.user, request.POST.get("callsign"), request.POST.get("mode", "allow"), trustee
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return _back()
    messages.success(request, f"{authority.callsign} added. Now add the people on its list.")
    return _back(authority)


@login_required
@require_POST
def change(request, pk):
    authority = _managed(request, pk)
    if authority is None:
        return HttpResponseForbidden("You don't keep this callsign's list.")
    what = request.POST.get("do", "")
    try:
        if what == "mode":
            mode = request.POST.get("mode", "")
            if mode not in CallsignAuthority.Mode.values:
                raise ValueError("Choose allow list or deny list.")
            authority.mode, authority.modified_by = mode, request.user
            authority.save(update_fields=["mode", "modified_by", "modified_at"])
            messages.success(request, f"{authority.callsign}: {authority.get_mode_display()}.")
        elif what == "trustee" and access.is_admin(request.user):
            who = request.POST.get("trustee", "").strip()
            authority.trustee = callsigns.find_user(who) if who else None
            authority.modified_by = request.user
            authority.save(update_fields=["trustee", "modified_by", "modified_at"])
            messages.success(request, f"{authority.callsign}: trustee saved.")
        elif what in ("backup_add", "backup_remove"):
            if not (access.is_admin(request.user) or authority.trustee_id == request.user.pk):
                return HttpResponseForbidden("Only the trustee or an administrator names backups.")
            if what == "backup_add":
                person = callsigns.find_user(request.POST.get("who"))
                if person.pk == authority.trustee_id:
                    raise ValueError("That's the trustee.")
                authority.backup_trustees.add(person)
                label = person.callsign or person.username
                messages.success(request, f"{authority.callsign}: {label} is a backup trustee.")
            else:
                authority.backup_trustees.remove(int(request.POST.get("user") or 0))
                messages.success(request, f"{authority.callsign}: backup trustee removed.")
        elif what == "add":
            person = callsigns.find_user(request.POST.get("who"))
            callsigns.add_entry(
                authority,
                request.user,
                person,
                _date(request.POST.get("starts_on")) or timezone.localdate(),
                _date(request.POST.get("ends_on")),
                request.POST.get("note", ""),
            )
            messages.success(
                request, f"{authority.callsign}: {person.callsign or person.username} added."
            )
        elif what == "end":
            row = get_object_or_404(
                CallsignAuthorization, pk=request.POST.get("entry"), authority=authority
            )
            yesterday = timezone.localdate() - timedelta(days=1)
            if row.starts_on > yesterday:
                row.delete()  # started today or not yet: just remove it
            else:  # ends take effect now: the last day it applied was yesterday
                row.ends_on, row.modified_by = yesterday, request.user
                row.save(update_fields=["ends_on", "modified_by", "modified_at"])
            messages.success(request, f"{authority.callsign}: ended.")
        elif what == "delete" and access.is_admin(request.user):
            call = authority.callsign
            authority.delete()
            messages.success(request, f"{call}'s list removed.")
            return _back()
        else:
            return HttpResponseForbidden("Unknown change.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return _back(authority)
