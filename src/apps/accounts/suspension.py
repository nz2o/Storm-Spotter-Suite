"""Suspending and banning accounts (FR-109; owner decisions 2026-12-07).

- **Moderators** suspend for at most 48 hours; the account comes back on its own when the
  time is up. They can't act on administrators or other moderators, or change what an
  administrator did (a ban, or an administrator's suspension).
- **Administrators** suspend or ban / lock anyone but themselves (moderators included),
  with an end date or without one (until lifted).
- **Every suspension or ban notifies the administrators**: a short Slack notice in the
  Config → Accounts admin channel (when set) and an email to each administrator (when the
  site sends email).

A suspended account can't sign in (User.is_active off; Django signs it out on its next
request). Lifting, or the end passing, turns it back on unless the person has also
deactivated their own account (FR-119), which only an administrator reverses.
"""

import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import User, UserSuspension

logger = logging.getLogger(__name__)

MODERATOR_MAX = timedelta(hours=48)
MODERATOR_ROLE = "moderator"

# (key, label, hours or None). Moderators get the ones within 48 hours.
DURATIONS = [
    ("1h", "1 hour", 1),
    ("6h", "6 hours", 6),
    ("12h", "12 hours", 12),
    ("24h", "24 hours", 24),
    ("48h", "48 hours", 48),
    ("3d", "3 days", 72),
    ("7d", "7 days", 168),
    ("30d", "30 days", 720),
]
UNTIL_DATE, NO_END = "date", "none"


class SuspendError(Exception):
    pass


def is_admin(user):
    return bool(
        user is not None
        and user.is_authenticated
        and (user.is_superuser or user.groups.filter(name="administrator").exists())
    )


def is_moderator(user):
    return bool(
        user is not None
        and user.is_authenticated
        and user.groups.filter(name=MODERATOR_ROLE).exists()
    )


def level(user):
    """ "admin", "moderator" or None: what this person may do here."""
    if user is None or not user.is_authenticated or not user.is_active:
        return None
    if is_admin(user):
        return "admin"
    if is_moderator(user) and getattr(user, "is_approved", False):
        return "moderator"
    return None


def durations(actor):
    lvl = level(actor)
    if lvl == "admin":
        return DURATIONS
    if lvl == "moderator":
        return [d for d in DURATIONS if d[2] <= MODERATOR_MAX.total_seconds() / 3600]
    return []


def current(user):
    return (
        UserSuspension.objects.filter(user=user, lifted_at__isnull=True)
        .select_related("suspended_by")
        .first()
    )


def _by_admin(suspension):
    by = suspension.suspended_by
    return suspension.kind == UserSuspension.Kind.BAN or (by is not None and is_admin(by))


def why_not_suspend(actor, target):
    """None if actor may suspend target now, else the reason."""
    lvl = level(actor)
    if lvl is None:
        return "Only moderators and administrators can suspend accounts."
    if actor.pk == target.pk:
        return "You can't suspend your own account."
    if lvl == "moderator":
        if is_admin(target) or target.is_staff:
            return "Moderators can't suspend administrators."
        if is_moderator(target):
            return "Only administrators can suspend a moderator."
        open_ = current(target)
        if open_ is not None and _by_admin(open_):
            return "An administrator has already suspended or banned this account."
    return None


def why_not_lift(actor, suspension):
    lvl = level(actor)
    if lvl == "admin":
        return None
    if lvl == "moderator" and not _by_admin(suspension):
        return None
    return "Only an administrator can lift this."


def suspend(target, by, reason, kind=UserSuspension.Kind.SUSPEND, expires_at=None, now=None):
    """Suspend (or ban) target. Returns the new UserSuspension. Replaces an open one."""
    now = now or timezone.now()
    problem = why_not_suspend(by, target)
    if problem:
        raise SuspendError(problem)
    reason = (reason or "").strip()
    if not reason:
        raise SuspendError("A reason is required.")
    if kind not in UserSuspension.Kind.values:
        raise SuspendError("Unknown kind.")
    if expires_at is not None and expires_at <= now:
        raise SuspendError("The end has to be in the future.")
    if level(by) == "moderator":
        if kind != UserSuspension.Kind.SUSPEND:
            raise SuspendError("Only administrators can ban an account.")
        if expires_at is None or expires_at - now > MODERATOR_MAX + timedelta(seconds=5):
            raise SuspendError("Moderators can suspend for 48 hours at most.")
    with transaction.atomic():
        UserSuspension.objects.filter(user=target, lifted_at__isnull=True).update(
            lifted_at=now, lifted_by=by
        )
        suspension = UserSuspension.objects.create(
            user=target, kind=kind, reason=reason, suspended_at=now, suspended_by=by,
            expires_at=expires_at,
        )  # fmt: skip
        target.is_active = False
        target.modified_by = by
        target.save(update_fields=["is_active", "modified_by", "modified_at"])
        transaction.on_commit(lambda: notify_admins(suspension))
    return suspension


def _restore(user, by=None):
    """Turn sign-in back on if nothing else keeps it off."""
    if UserSuspension.objects.filter(user=user, lifted_at__isnull=True).exists():
        return
    if user.deactivated_at is not None or user.approval_status != User.Approval.APPROVED:
        return
    user.is_active = True
    user.modified_by = by
    user.save(update_fields=["is_active", "modified_by", "modified_at"])


def lift(suspension, by, now=None):
    problem = why_not_lift(by, suspension)
    if problem:
        raise SuspendError(problem)
    now = now or timezone.now()
    with transaction.atomic():
        suspension.lifted_at, suspension.lifted_by = max(now, suspension.suspended_at), by
        suspension.save(update_fields=["lifted_at", "lifted_by"])
        _restore(suspension.user, by)


def lift_expired(now=None):
    """Lift every open suspension whose end has passed. Returns how many."""
    now = now or timezone.now()
    count = 0
    due = UserSuspension.objects.filter(lifted_at__isnull=True, expires_at__lte=now)
    for suspension in due.select_related("user"):
        with transaction.atomic():
            suspension.lifted_at = max(now, suspension.suspended_at)
            suspension.save(update_fields=["lifted_at"])
            _restore(suspension.user)
        count += 1
    return count


def open_suspensions():
    return (
        UserSuspension.objects.filter(lifted_at__isnull=True)
        .select_related("user", "suspended_by")
        .order_by("expires_at", "-suspended_at")
    )


# --- notices ------------------------------------------------------------------------------


def _local(dt):
    from apps.core import timezones
    from apps.reports import config

    zone = config.get()["default_tz"]
    try:
        local = dt.astimezone(ZoneInfo(zone))
    except (KeyError, ValueError):
        return f"{dt:%Y-%m-%d %H:%M}Z"
    return f"{local:%Y-%m-%d %H:%M %Z}" if timezones.valid(zone) else f"{dt:%Y-%m-%d %H:%M}Z"


def describe(suspension):
    what = "banned / locked" if suspension.kind == UserSuspension.Kind.BAN else "suspended"
    until = f"until {_local(suspension.expires_at)}" if suspension.expires_at else "with no end"
    return what, until


def notify_admins(suspension):
    """Tell the administrators about a suspension or ban (owner decision 2026-12-07)."""
    from .approval import post_admin_notice

    target, by = suspension.user, suspension.suspended_by
    name = target.get_full_name() or target.username
    if target.callsign:
        name += f" ({target.callsign})"
    actor = (by.get_full_name() or by.username) if by else "the system"
    role = "administrator" if by is not None and is_admin(by) else "moderator"
    what, until = describe(suspension)
    text = f"⛔ {name} was {what} {until} by {actor} ({role}). Reason: {suspension.reason}"
    post_admin_notice(text, "/config/accounts/#suspended")
    if not settings.EMAIL_CONFIGURED:
        return
    admins = (
        User.objects.filter(is_active=True)
        .filter(models_q_admin())
        .exclude(email="")
        .values_list("email", flat=True)
        .distinct()
    )
    recipients = sorted(set(admins))
    if not recipients:
        return
    try:
        send_mail(
            settings.ACCOUNT_EMAIL_SUBJECT_PREFIX + f"Account {what}: {name}",
            text + "\n\nSee Config → Accounts in the admin panel to review or lift it.\n",
            settings.DEFAULT_FROM_EMAIL,
            recipients,
        )
    except Exception:
        logger.exception("could not email administrators about suspension %s", suspension.pk)


def models_q_admin():
    from django.db.models import Q

    return Q(is_superuser=True) | Q(groups__name="administrator")
