"""Which callsign a person may operate as on a net (owner decision 2026-12-08).

- **Amateur radio**: their own callsign, always; another callsign when its list allows it
  on that day (see CallsignAuthority: allow list or deny list, kept by an administrator or
  the callsign's trustee; the trustee may always use it).
- **GMRS**: the GMRS callsign on their profile, unit number included (WRQB638/2). Family
  members' unit numbers are self-declared: the license holder's immediate family may use
  the holder's callsign.
- **Chat**: no callsign; the person's display name.
"""

from django.db.models import Q
from django.db.models.functions import Upper
from django.utils import timezone

from .models import CallsignAuthority, CallsignAuthorization

SERVICES = {"amateur": "Amateur radio", "gmrs": "GMRS", "chat": "Chat"}


def chat_name(user):
    return (user.get_full_name() or user.username)[:150]


def _today():
    return timezone.localdate()


def may_use(user, callsign, on=None):
    """May this person operate as this amateur callsign on that day?"""
    call = (callsign or "").strip().upper()
    if not call or not getattr(user, "is_authenticated", False):
        return False
    if (user.callsign or "").upper() == call:
        return True
    authority = CallsignAuthority.objects.filter(callsign__iexact=call).first()
    if authority is None:
        return False
    if authority.trustee_id == user.pk:
        return True
    on = on or _today()
    listed = any(e.current(on) for e in authority.entries.filter(user=user))
    if authority.mode == CallsignAuthority.Mode.ALLOW:
        return listed
    return bool(user.callsign) and not listed  # deny list: licensed people, unless listed


def amateur_choices(user, on=None):
    """[callsign, ...] this person may operate as today: their own first."""
    on = on or _today()
    out = [user.callsign.upper()] if user.callsign else []
    current = Q(starts_on__lte=on) & (Q(ends_on__isnull=True) | Q(ends_on__gte=on))
    candidates = CallsignAuthority.objects.filter(
        Q(trustee=user)
        | Q(mode="allow", entries__in=CallsignAuthorization.objects.filter(current, user=user))
        | (Q(mode="deny") if user.callsign else Q(pk__in=[]))
    ).distinct()
    for authority in candidates.order_by(Upper("callsign")):
        call = authority.callsign.upper()
        if call not in out and may_use(user, call, on):
            out.append(call)
    return out


def choices(user, service, on=None):
    """What this person may act as on a net of this service, best first."""
    if service == "gmrs":
        return [user.gmrs_callsign.upper()] if user.gmrs_callsign else []
    if service == "chat":
        return [chat_name(user)]
    return amateur_choices(user, on)


def check(user, service, operating_as, on=None):
    """The callsign (or chat name) to record, or raise ValueError saying why not."""
    allowed = choices(user, service, on)
    if not allowed:
        raise ValueError(
            "A GMRS net needs a GMRS callsign on your profile."
            if service == "gmrs"
            else "An amateur radio net needs a callsign you may use: your own on your "
            "profile, or one you're authorized for."
        )
    if not operating_as:
        return allowed[0]
    value = operating_as.strip()
    if service != "chat":
        value = value.upper()
    if value not in allowed:
        raise ValueError(f"You aren't authorized to operate as {value} today.")
    return value


def managed_by(user):
    """The callsign lists this person may edit: all for administrators, else theirs."""
    from apps.nets.access import is_admin

    qs = CallsignAuthority.objects.all()
    if not is_admin(user):
        qs = qs.filter(Q(trustee=user) | Q(backup_trustees=user)).distinct()
    return qs.select_related("trustee").order_by(Upper("callsign"))


def keeps_any(user):
    """Is this person the trustee or a backup trustee of any callsign? (The Authorizations
    tab.)"""
    if not getattr(user, "is_authenticated", False):
        return False
    return CallsignAuthority.objects.filter(Q(trustee=user) | Q(backup_trustees=user)).exists()


# --- keeping the lists (administrators, and each callsign's trustee) ----------------------


def find_user(who):
    """The approved, active account with this callsign or username, or ValueError."""
    from django.contrib.auth import get_user_model

    who = (who or "").strip()
    User = get_user_model()
    found = list(
        User.objects.filter(approval_status="approved", is_active=True)
        .filter(Q(callsign__iexact=who) | Q(username__iexact=who))
        .distinct()[:2]
        if who
        else []
    )
    if len(found) != 1:
        raise ValueError(
            f"No approved account has the callsign or username “{who}”."
            if not found
            else f"More than one account matches “{who}”."
        )
    return found[0]


def add_authority(by, callsign, mode="allow", trustee=None):
    import re

    call = (callsign or "").strip().upper()
    if not re.match(r"^[A-Z0-9/]{3,10}$", call):
        raise ValueError("Enter a callsign: 3–10 letters and numbers.")
    if mode not in CallsignAuthority.Mode.values:
        raise ValueError("Choose allow list or deny list.")
    if CallsignAuthority.objects.filter(callsign__iexact=call).exists():
        raise ValueError(f"{call} already has a list.")
    return CallsignAuthority.objects.create(
        callsign=call, mode=mode, trustee=trustee, created_by=by, modified_by=by
    )


def add_entry(authority, by, user, starts_on, ends_on=None, note=""):
    if starts_on is None:
        raise ValueError("Give the start date.")
    if ends_on is not None and ends_on < starts_on:
        raise ValueError("The end date can't be before the start date.")
    return CallsignAuthorization.objects.create(
        authority=authority, user=user, starts_on=starts_on, ends_on=ends_on,
        note=(note or "").strip()[:200], created_by=by, modified_by=by,
    )  # fmt: skip
