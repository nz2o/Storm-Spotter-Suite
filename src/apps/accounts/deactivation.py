"""Deactivating an account (FR-119, FR-120; owner decisions 2026-12-05 and 2026-12-07).

A person can deactivate their own account but not delete it. Deactivated:

- they can't sign in (is_active is off), and only an administrator can reactivate them;
- phone numbers, emails and the emergency contact are kept but shown to administrators
  only (apps.accounts.sharing, apps.reports.access);
- name and callsign stay on past reports and net logs;
- Home and Work stay saved but aren't shown (only ever on their own map);
- they're left out of the spotter directory, and their profile shows others only the name
  and callsign.
"""

from django.db import transaction

from .models import User


def deactivate(user, now):
    with transaction.atomic():
        user.is_active = False
        user.deactivated_at = now
        user.modified_by = user
        user.save(update_fields=["is_active", "deactivated_at", "modified_by", "modified_at"])


def reactivate(user, by):
    """Administrators only (the views check). An open suspension or ban still keeps the
    account off until it's lifted or runs out."""
    from .models import UserSuspension

    with transaction.atomic():
        user.is_active = not UserSuspension.objects.filter(
            user=user, lifted_at__isnull=True
        ).exists()
        user.deactivated_at = None
        user.modified_by = by
        user.save(update_fields=["is_active", "deactivated_at", "modified_by", "modified_at"])


def deactivated_users():
    return User.objects.filter(deactivated_at__isnull=False).order_by("-deactivated_at")
