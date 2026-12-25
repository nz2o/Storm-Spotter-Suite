"""Who sees what of a person's profile (FR-96, FR-97, FR-120; owner decisions 2026-12-07).

Profiles are seen only by signed-in, approved users. Each person chooses, per field group,
whether it's shared with **spotters** (every signed-in, approved user) or only with
**officials**:

- administrators, moderators, and the Public safety / EMA / NWS role: always;
- the Net control role: while a net is active, and otherwise for people who took part in a
  net they ran (checked in, or had a report in its queue);
- whoever opened a net without the Net control role: only while they're its acting NCS
  (they lose it when someone takes over or the net is secured).

Name and amateur callsign are always shown (they're on reports and net logs anyway), and
so is an administrator's trained-spotter mark. A person who turns their profile off shows
spotters only those; officials still see what's shared with officials.

A deactivated account (FR-119/120) shows everyone but administrators only the name and
callsign. Administrators see everything, always.
"""

from django.db.models import Q

SPOTTERS, OFFICIALS = "spotters", "officials"
LEVELS = [(SPOTTERS, "Other spotters"), (OFFICIALS, "Officials only")]

# (key, label, default). Order is the profile page's order.
FIELDS = [
    ("photo", "Profile photo", SPOTTERS),  # FR-94 (apps.accounts.avatars)
    ("gmrs", "GMRS callsign", SPOTTERS),
    ("radio_ids", "DMR ID and public safety radio ID", SPOTTERS),
    ("training", "Spotter training dates", SPOTTERS),
    ("cwas", "Your CWAs", SPOTTERS),
    ("phones", "Phone numbers", OFFICIALS),
    ("email", "Email address", OFFICIALS),
    ("emergency", "Emergency contact", OFFICIALS),
    # Location history (apps.accounts.trail): "officials" here means administrators, public
    # safety, and net control for their nets only.
    ("trail", "Location history (trail)", OFFICIALS),
]
DEFAULTS = {key: default for key, _, default in FIELDS}
LABELS = {key: label for key, label, _ in FIELDS}

MODERATOR_ROLE = "moderator"
PUBLIC_SAFETY_ROLE = "public_safety"


def levels(user):
    """{field: level} for this person, defaults filled in."""
    saved = user.profile_sharing if isinstance(user.profile_sharing, dict) else {}
    return {
        key: saved.get(key) if saved.get(key) in (SPOTTERS, OFFICIALS) else default
        for key, default in DEFAULTS.items()
    }


def can_view_profiles(viewer):
    return bool(
        viewer is not None
        and viewer.is_authenticated
        and viewer.is_active
        and getattr(viewer, "is_approved", False)
    )


def is_admin(viewer):
    from apps.nets.access import is_admin as nets_is_admin

    return nets_is_admin(viewer)


def took_part(subject, ran_by):
    """Did subject check in to, or have a report in the queue of, a net ran_by was NCS on?"""
    from apps.nets.models import Net

    nets = Net.objects.filter(shifts__user=ran_by)
    return (
        Net.objects.filter(pk__in=nets)
        .filter(Q(stations__user=subject) | Q(queue__report__submitted_by=subject))
        .exists()
    )


def report_in_their_net(report, ran_by):
    """Was the report in the queue of a net ran_by was NCS on, or did its sender take part
    in one?"""
    from apps.nets.models import Net

    nets = Net.objects.filter(pk__in=Net.objects.filter(shifts__user=ran_by))
    match = Q(queue__report=report)
    if report.submitted_by_id:
        match |= Q(stations__user_id=report.submitted_by_id)
        match |= Q(queue__report__submitted_by_id=report.submitted_by_id)
    return nets.filter(match).exists()


class Viewer:
    """One viewer's standing, worked out once (roles, the active net) for pages that show
    many people, e.g. the map's report popups or the directory."""

    def __init__(self, viewer):
        self.user = viewer
        self.ok = can_view_profiles(viewer)
        self.admin = self.ok and is_admin(viewer)
        self._always = self._role = self._ncs = self._net_active = False
        self._public_safety = self._moderator = False
        self._report_nets = {}
        self._took_part = {}
        if self.ok and not self.admin:
            from apps.nets import access as net_access

            from .roles import names as role_names

            roles = set(role_names(viewer))
            self._always = bool(roles & {MODERATOR_ROLE, PUBLIC_SAFETY_ROLE})
            self._public_safety = PUBLIC_SAFETY_ROLE in roles
            self._moderator = MODERATOR_ROLE in roles
            self._role = net_access.ROLE in roles
            self._net_active = net_access.active_net() is not None
            self._ncs = net_access.ncs_of_open(viewer)

    def official(self, subject=None):
        """May this viewer see fields shared with officials (of subject, when given)?"""
        if not self.ok:
            return False
        if self.admin or self._always or self._ncs:
            return True
        if self._role:
            if self._net_active:
                return True
            if subject is None:
                return False
            if subject.pk not in self._took_part:
                self._took_part[subject.pk] = took_part(subject, self.user)
            return self._took_part[subject.pk]
        return False

    def visible(self, subject):
        return visible(self.user, subject, ctx=self)

    def report_phones(self, report):
        """May this viewer see the phone numbers on a storm report (the sender's and third
        parties'; owner decisions 2026-12-07)? Administrators, the Public safety role,
        moderators (they verify reports) and the acting NCS: yes (FR-97). The Net control
        role: while a net is active, or for a report in (or from someone who took part in)
        a net they ran."""
        if not self.ok:
            return False
        if self.admin or self._public_safety or self._moderator or self._ncs:
            return True
        if not self._role:
            return False
        if self._net_active:
            return True
        if report.pk not in self._report_nets:
            self._report_nets[report.pk] = report_in_their_net(report, self.user)
        return self._report_nets[report.pk]


def is_official(viewer, subject=None):
    """May viewer see fields shared with officials (of subject, when given)?"""
    return Viewer(viewer).official(subject)


def visible(viewer, subject, ctx=None):
    """The set of field groups viewer may see of subject (always-shown fields aside).
    Empty when viewer can't see profiles at all. ctx: a Viewer for viewer, to reuse."""
    ctx = ctx or Viewer(viewer)
    if not ctx.ok:
        return set()
    if viewer.pk == subject.pk or ctx.admin:
        return set(DEFAULTS)
    if subject.is_deactivated or not subject.is_active:
        return set()
    if ctx.official(subject):
        return set(DEFAULTS)
    if not subject.profile_public:
        return set()
    return {key for key, level in levels(subject).items() if level == SPOTTERS}


def profile(viewer, subject):
    """What viewer may see of subject, as a dict for the profile page (None: not at all)."""
    if not can_view_profiles(viewer):
        return None
    shown = visible(viewer, subject)
    hidden_account = (subject.is_deactivated or not subject.is_active) and not (
        viewer.pk == subject.pk or is_admin(viewer)
    )
    data = {
        "user": subject,
        "name": subject.get_full_name() or subject.username,
        "callsign": subject.callsign or "",
        "trained": subject.is_trained_spotter,
        "deactivated": subject.is_deactivated,
        "inactive": hidden_account,
        "limited": not hidden_account and not shown and not subject.profile_public,
        "shown": shown,
    }
    if "gmrs" in shown:
        data["gmrs"] = subject.gmrs_callsign or ""
    if "radio_ids" in shown:
        data["dmr_id"], data["radio_id"] = subject.dmr_id, subject.radio_id
    if "training" in shown:
        data["training_first"] = subject.spotter_training_first
        data["training_latest"] = subject.spotter_training_latest
    if "cwas" in shown:
        from .models import UserOffice

        data["cwas"] = [
            (uo.office_id, uo.office.name, uo.is_primary)
            for uo in UserOffice.objects.filter(user=subject)
            .select_related("office")
            .order_by("-is_primary", "office_id")
        ]
    if "phones" in shown:
        data["phones"] = [
            (p.number, p.get_kind_display(), p.is_primary)
            for p in subject.phones.order_by("-is_primary", "pk")
        ]
    if "email" in shown:
        data["email"] = subject.email
    if "emergency" in shown:
        data["emergency"] = (subject.emergency_contact_name, subject.emergency_contact_phone)
    return data
