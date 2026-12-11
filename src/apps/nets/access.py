"""Who may do what with a net (owner decision 2026-12-01).

- Anyone approved, with a complete profile, may *start* a net when none is
  active and a watch or warning is in effect for the site's CWAs (the rule is a Config →
  Nets setting). The first to start it becomes NCS.
- People with the Net control role (and administrators) may start a net at any time and
  take over NCS from whoever is acting.
- The acting NCS, role holders and administrators *operate* the net; other approved
  users can watch it read-only.
"""

from django.db.models import Q
from django.utils import timezone

from apps.alerts.models import Alert

from . import config
from .models import Net

ROLE = "net_control"
MANAGER = "net_manager"


def is_admin(user):
    return bool(
        user.is_authenticated
        and (user.is_superuser or user.groups.filter(name="administrator").exists())
    )


def has_role(user):
    """Net control: the Net control role, the Net Manager role (which includes it), or an
    administrator."""
    return bool(
        user.is_authenticated and user.groups.filter(name__in=[ROLE, MANAGER]).exists()
    ) or is_admin(user)


def is_manager(user):
    return bool(user.is_authenticated and user.groups.filter(name=MANAGER).exists())


def can_schedule(user):
    """Keep net schedules (owner decision 2026-12-08): administrators and Net Managers; while
    no one holds Net Manager, members of the Net control role."""
    if not can_view(user):
        return False
    if is_admin(user) or is_manager(user):
        return True
    from django.contrib.auth import get_user_model

    managers = get_user_model().objects.filter(groups__name=MANAGER, is_active=True)
    return not managers.exists() and user.groups.filter(name=ROLE).exists()


def can_view(user):
    return bool(user.is_authenticated and user.is_active and user.is_approved)


def why_not_ncs(user, service=None):
    """Why this person can't act as NCS (on a net of this service), or None. An amateur net
    needs a callsign they may use (their own or an authorized one), a GMRS net their GMRS
    callsign; a chat net needs none (owner decision 2026-12-08)."""
    from apps.accounts import callsigns

    if not can_view(user):
        return "Sign in with an approved account."
    if service and not callsigns.choices(user, service):
        return (
            "Net control of a GMRS net needs a GMRS callsign on your profile."
            if service == "gmrs"
            else "Net control of an amateur radio net needs a callsign you may use: your "
            "own on your profile, or one you're authorized for."
        )
    missing = user.missing_profile_items()
    if missing:
        return "Add " + ", ".join(missing) + " to your profile first."
    return None


def open_nets():
    """Every open net (active, standby or waiting), newest first. Several can be open, one
    per organization (and one with none) (owner request 2026-12-10)."""
    return Net.objects.filter(status__in=Net.OPEN).order_by("-activated_at")


def active_net():
    """The most recently opened open net, or None."""
    return open_nets().first()


def open_for(organization):
    """The open net of this organization (None: the open net with no organization)."""
    org_id = getattr(organization, "pk", organization)
    return open_nets().filter(organization_id=org_id).first()


def ncs_of_open(user):
    """Is this person NCS of any open net?"""
    from .models import NcsShift

    return (
        bool(user.is_authenticated)
        and NcsShift.objects.filter(
            user=user, ended_at__isnull=True, net__status__in=Net.OPEN
        ).exists()
    )


def qualifying_alerts(now=None):
    """Active watches and warnings for the selected CWAs, most important first."""
    now = now or timezone.now()
    return (
        Alert.objects.filter(status=Alert.Status.ACTIVE, office__is_selected=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .filter(Q(event_type__name__iendswith=" warning") | Q(event_type__name__iendswith=" watch"))
        .select_related("event_type")
        .order_by("event_type__priority", "-last_sent_at")
    )


def start_check(user, service=None, ignore_open=True, organization=False):
    """(allowed, reason, opened_under_alert). opened_under is set when the person may start
    only because of an active watch or warning. With an organization given (None: no
    organization), it's refused while that organization's net is open."""
    problem = why_not_ncs(user, service)
    if problem:
        return False, problem, None
    if organization is not False:
        current = open_for(organization)
        if current is not None:
            whose = f"{organization}'s" if organization else "A"
            return False, f"{whose} net is already open: {current.name}.", None
    if has_role(user):
        return True, "", None
    rule = config.get()["start_rule"]
    if rule == "anyone":
        return True, "", None
    if rule == "warning":
        alert = qualifying_alerts().first()
        if alert is not None:
            return True, "", alert
        return (
            False,
            "Without the Net control role, a net can be started only while a watch or warning "
            "is in effect for this area.",
            None,
        )
    return False, "Only people with the Net control role can start a net.", None


def can_start(user):
    return start_check(user)[0]


def is_ncs(user, net):
    shift = net.current_shift() if net.is_open else None
    return bool(shift and user.is_authenticated and shift.user_id == user.pk)


def can_take_over(user, net):
    """Take over NCS; on a net waiting for an NCS, anyone who may start a net can take it."""
    if net.is_waiting:
        return start_check(user, net.service)[0]
    return (
        net.is_open
        and has_role(user)
        and why_not_ncs(user, net.service) is None
        and not is_ncs(user, net)
    )


def can_cancel(user, net):
    """Cancel the net instead of running it (owner request 2026-12-10), while no one has
    checked in: net control; on a net waiting for an NCS, anyone who could take NCS and
    whoever keeps the schedules."""
    from . import service

    if not can_view(user) or not service.can_cancel(net):
        return False
    if net.is_waiting:
        return can_take_over(user, net) or can_schedule(user)
    return can_operate(user, net)


def can_operate(user, net):
    """Check stations in and out, write the log, verify and disposition reports."""
    if not can_view(user) or not net.is_open:
        return False
    return is_ncs(user, net) or has_role(user)


def can_disposition(user, net):
    """Verify and disposition reports: also after the net is secured (FR-66 note), by role
    holders and anyone who was NCS on it."""
    if not can_view(user):
        return False
    if net.is_open:
        return can_operate(user, net)
    return has_role(user) or net.shifts.filter(user=user).exists()
