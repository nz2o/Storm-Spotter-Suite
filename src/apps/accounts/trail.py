"""Who may see a person's location history, their trail (owner decision 2026-12-08).

- The person themselves, administrators and the Public safety / EMA / NWS role: all of it
  (what's kept: 5 days up to the site's limit).
- Net control: for their net only, i.e. while the person was checked in to a net the viewer
  was NCS on (or, with the Net control role, the active net).
- Other spotters: all of it, if the person shares their trail with spotters (Profile → Who
  sees my profile) and their profile is on.
- A deactivated or suspended account's trail: administrators only (FR-120).
"""

from django.db.models import Q
from django.utils import timezone

from . import sharing
from .models import LocationFix


def windows(viewer, subject):
    """[(start, end or None)] of subject's check-ins on nets viewer ran (or the active net,
    for the Net control role)."""
    from apps.nets import access as net_access
    from apps.nets.models import Net, Station

    nets = Net.objects.filter(shifts__user=viewer)
    if net_access.has_role(viewer):
        nets = Net.objects.filter(Q(pk__in=nets) | Q(status__in=Net.OPEN))
    return list(
        Station.objects.filter(net__in=nets, user=subject)
        .values_list("checked_in_at", "checked_out_at")
        .distinct()
    )


def scope(viewer, subject):
    """ "all", a list of time windows, or None (not allowed)."""
    ctx = sharing.Viewer(viewer)
    if not ctx.ok:
        return None
    if viewer.pk == subject.pk or ctx.admin:
        return "all"
    if subject.is_deactivated or not subject.is_active:
        return None
    if ctx._public_safety:
        return "all"
    if sharing.levels(subject)["trail"] == sharing.SPOTTERS and subject.profile_public:
        return "all"
    found = windows(viewer, subject)
    return found or None


def fixes(viewer, subject, since=None):
    """The trail viewer may see, oldest first, or None if not allowed."""
    allowed = scope(viewer, subject)
    if allowed is None:
        return None
    qs = LocationFix.objects.filter(user=subject)
    if since is not None:
        qs = qs.filter(at__gte=since)
    if allowed != "all":
        window_q = Q()
        for start, end in allowed:
            window_q |= Q(at__gte=start, at__lte=end or timezone.now())
        qs = qs.filter(window_q)
    return list(qs.order_by("at").values_list("at", "location", "accuracy_m", "status", "source"))
