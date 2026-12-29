"""Accounts: users, phones, login events, policy acceptance, suspensions.

Emails: a user's multiple email addresses (FR-51) live in django-allauth's
account_emailaddress table (email, verified, primary). User.email mirrors the primary.
Roles (FR-23): Django auth groups "administrator", "moderator", "standard" (seeded).
"""

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.contrib.gis.db import models as gis
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.db.models.functions import Upper

from apps.core.models import AuditModel

CALLSIGN_RE = r"^[A-Z0-9/]{3,10}$"
E164_RE = r"^\+[1-9][0-9]{6,14}$"


def default_dm_events():
    return ["Tornado Warning"]


class User(AbstractUser):
    """Person account. first_name/last_name hold the required full name (FR-51).

    Every account needs a human's approval: self-service signups start "pending" until an
    administrator approves them; accounts an administrator creates are approved.
    """

    class Approval(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    # Amateur radio / GMRS identity (FR-51). Stored upper-case; unique when present.
    callsign = models.CharField(max_length=10, null=True, blank=True)  # noqa: DJ001  NULL = none; unique only when set
    gmrs_callsign = models.CharField(max_length=10, null=True, blank=True)  # noqa: DJ001  NULL = none; unique only when set
    # Numeric radio IDs (owner decision 2026-12-02): a DMR ID (RadioID.net) and a public
    # safety radio / unit ID. Digits only; shown with the person's storm reports.
    dmr_id = models.CharField(max_length=10, blank=True, default="")
    radio_id = models.CharField(max_length=10, blank=True, default="")

    spotter_training_first = models.DateField(null=True, blank=True)
    spotter_training_latest = models.DateField(null=True, blank=True)
    # Zone the person enters local times in (storm reports); blank = the site default.
    time_zone = models.CharField(max_length=64, blank=True, default="")
    # Marked by an administrator (the training dates above are self-reported). Reports
    # record whether their sender was marked trained at the time.
    trained_spotter_at = models.DateTimeField(null=True, blank=True)
    trained_spotter_by = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    emergency_contact_name = models.CharField(max_length=150, blank=True, default="")
    emergency_contact_phone = models.CharField(max_length=16, blank=True, default="")

    slack_user_id = models.CharField(max_length=20, null=True, blank=True)  # noqa: DJ001  NULL = none; unique only when set
    offices = models.ManyToManyField(
        "alerts.Office",
        through="UserOffice",
        related_name="members",
        blank=True,
        help_text="CWAs the user belongs to; one may be marked primary.",
    )

    # FR-86: where to put the person on the map when the device can't say and they have no
    # Home place. zip_location is resolved when the profile is saved (Census ZIP centres,
    # else the site's geocoders).
    zip_code = models.CharField(max_length=5, blank=True, default="")
    zip_location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    # People positions (owner request 2026-12-18): with no current position, the layer (for
    # administrators) may show this person at their saved Home place (else their ZIP code
    # centre), only if they opt in here. Off: their FCC license address, if any.
    home_in_positions = models.BooleanField(default=False)
    # Home radar (owner request 2026-12-24): a NEXRAD site id ("BMX") the map's single-site
    # radar always uses, overriding the automatic choice (apps.alerts.auto_radar). Empty:
    # automatic.
    home_radar = models.CharField(max_length=3, blank=True, default="")
    # My Alerts (owner requests 2026-12-19), set in Places → Location tracking:
    # - Slack direct messages when their position is inside an alert of these event types
    #   (EventType names); Tornado Warning unless they change it.
    dm_events = ArrayField(models.CharField(max_length=100), default=default_dm_events, blank=True)
    # - a position older than this (minutes) gives way to their FCC license address, else
    #   their Home or Work (whichever was set last).
    my_alerts_stale_minutes = models.PositiveSmallIntegerField(default=60)
    # - pop-up notices in the app: new My Alerts, and APRS messages received.
    toast_my_alerts = models.BooleanField(default=False)
    toast_aprs = models.BooleanField(default=False)
    # @-mention me in Slack alert posts when I'm inside (if Config → Slack Streams → Alert
    # cards allows mentions; owner request 2026-12-19).
    slack_mention_inside = models.BooleanField(default=False)

    # FR-101: self-attestation of age >= 13, timestamped at registration.
    age_attested_at = models.DateTimeField(null=True, blank=True)
    # FR-196. Empty for existing members and once setup is finished.
    onboarding_step = models.CharField(max_length=16, default="", blank=True, editable=False)
    # FR-64: presence, updated by throttled middleware.
    last_seen_at = models.DateTimeField(null=True, blank=True)

    # Account approval (human in the loop). Signup sets "pending" explicitly; the default
    # covers accounts made by administrators, the bootstrap admin and existing rows.
    approval_status = models.CharField(
        max_length=10, choices=Approval.choices, default=Approval.APPROVED
    )
    approval_decided_by = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    approval_decided_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.TextField(blank=True, default="")

    # FR-96: the profile other signed-in users see. Off: spotters see only the name and
    # callsign (as on reports) and the person isn't in the spotter directory. sharing maps
    # a field group (apps.accounts.sharing.FIELDS) to "spotters" or "officials"; a group
    # missing from it uses its default.
    profile_public = models.BooleanField(default=True)
    profile_sharing = models.JSONField(default=dict, blank=True)
    # FR-119: set when the person deactivated their own account (is_active is then False).
    # Only an administrator can reactivate it. Contact details are kept but shown only to
    # administrators while it's set (FR-120).
    deactivated_at = models.DateTimeField(null=True, blank=True)
    # FR-94/FR-180: which profile photo shows (apps.accounts.avatars.CHOICES). "auto": the
    # upload, then the sign-in photos in Config's order.
    avatar_choice = models.CharField(max_length=10, default="auto")

    modified_at = models.DateTimeField(auto_now=True)
    # FR-65. created_by is empty for self-service signups (and the bootstrap admin).
    created_by = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    modified_by = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "accounts_user"
        constraints = [
            models.UniqueConstraint(
                Upper("callsign"),
                condition=Q(callsign__isnull=False),
                name="accounts_user_callsign_uniq",
            ),
            models.UniqueConstraint(
                fields=["slack_user_id"],
                condition=Q(slack_user_id__isnull=False),
                name="accounts_user_slack_user_id_uniq",
            ),
            models.CheckConstraint(
                condition=Q(callsign__isnull=True) | Q(callsign__regex=CALLSIGN_RE),
                name="accounts_user_callsign_format",
            ),
            models.CheckConstraint(
                condition=Q(gmrs_callsign__isnull=True) | Q(gmrs_callsign__regex=CALLSIGN_RE),
                name="accounts_user_gmrs_callsign_format",
            ),
            models.CheckConstraint(
                condition=Q(dmr_id="") | Q(dmr_id__regex=r"^[0-9]{1,10}$"),
                name="accounts_user_dmr_id_digits",
            ),
            models.CheckConstraint(
                condition=Q(radio_id="") | Q(radio_id__regex=r"^[0-9]{1,10}$"),
                name="accounts_user_radio_id_digits",
            ),
            models.CheckConstraint(
                condition=Q(emergency_contact_phone="") | Q(emergency_contact_phone__regex=E164_RE),
                name="accounts_user_emergency_phone_e164",
            ),
            models.CheckConstraint(
                condition=Q(zip_code="") | Q(zip_code__regex=r"^[0-9]{5}$"),
                name="accounts_user_zip_code_format",
            ),
            models.CheckConstraint(
                condition=Q(approval_status__in=["pending", "approved", "rejected"]),
                name="accounts_user_approval_status",
            ),
            models.CheckConstraint(
                condition=Q(spotter_training_first__isnull=True)
                | Q(spotter_training_latest__isnull=True)
                | Q(spotter_training_latest__gte=models.F("spotter_training_first")),
                name="accounts_user_training_dates_order",
            ),
            models.CheckConstraint(
                condition=Q(trained_spotter_at__isnull=True, trained_spotter_by__isnull=True)
                | Q(trained_spotter_at__isnull=False, trained_spotter_by__isnull=False),
                name="accounts_user_trained_spotter_recorded",
            ),
        ]
        indexes = [
            models.Index(fields=["last_seen_at"], name="accounts_user_last_seen_idx"),
            models.Index(
                fields=["date_joined"],
                condition=Q(approval_status="pending"),
                name="accounts_user_pending_idx",
            ),
        ]

    @property
    def is_trained_spotter(self):
        return self.trained_spotter_at is not None

    @property
    def is_deactivated(self):
        return self.deactivated_at is not None

    @property
    def is_approved(self):
        return self.approval_status == self.Approval.APPROVED

    def missing_profile_items(self):
        """What's still needed before submitting reports or using net control (FR-51)."""
        missing = []
        if not (self.first_name and self.last_name):
            missing.append("full name")
        if not self.pk or not self.phones.exists():
            missing.append("a phone number")
        if not (self.emergency_contact_name and self.emergency_contact_phone):
            missing.append("an emergency contact")
        return missing

    @property
    def profile_complete(self):
        return not self.missing_profile_items()

    @property
    def display_name(self):
        name = self.get_full_name() or self.username
        return f"{name} ({self.callsign})" if self.callsign else name


class UserOffice(models.Model):
    """A user's NWS offices/CWAs (FR-50 context): several allowed, at most one primary."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    office = models.ForeignKey("alerts.Office", on_delete=models.PROTECT, related_name="+")
    is_primary = models.BooleanField(default=False)

    class Meta:
        db_table = "accounts_user_office"
        constraints = [
            models.UniqueConstraint(fields=["user", "office"], name="accounts_user_office_uniq"),
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_primary=True),
                name="accounts_user_office_one_primary",
            ),
        ]


class SavedPlace(models.Model):
    """A person's own places on the map: Home and Work (owner request 2026-12-04; the start
    of FR-90/91's private named locations). Private: shown only to that person, on their
    own map, and as their position for net control while their status is Home or Work
    (owner decision 2026-12-08); never in reports or exports. With home_in_positions, also
    listed with NWS alerts they're inside, in the app and Slack (owner decision 2026-12-19).
    Kept but hidden while the account is deactivated (owner decision 2026-12-05); deleted
    when the account is removed."""

    class Kind(models.TextChoices):
        HOME = "home", "Home"
        WORK = "work", "Work"

    id = models.BigAutoField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_places"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    name = models.CharField(max_length=60, blank=True, default="")
    location = gis.PointField(srid=4326, spatial_index=False)
    address = models.CharField(
        max_length=200, blank=True, default="", help_text="What the person typed, if anything"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_saved_place"
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["home", "work"]), name="accounts_saved_place_kind"
            ),
            models.UniqueConstraint(fields=["user", "kind"], name="accounts_saved_place_one_each"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} of user {self.user_id}"


class UserPreferences(models.Model):
    """A person's display settings, kept with the account so they follow them to other
    devices (FR-84): map layers and theme, the recent-reports filter, panel sizes. One row
    per person, made the first time anything is saved; ``data`` maps a setting name (see
    apps.accounts.prefs.KEYS) to the JSON the page stored. ``sync`` off means the person
    chose to keep settings on each device only, and ``data`` is then empty."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="preferences",
    )
    sync = models.BooleanField(default=True)
    data = models.JSONField(default=dict, blank=True)
    reset_at = models.DateTimeField(
        null=True, blank=True, help_text="Last 'Reset display settings': browsers drop their copies"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_user_preferences"
        verbose_name_plural = "user preferences"

    def __str__(self):
        return f"Preferences of user {self.user_id}"


class UserPhone(AuditModel):
    """A user's phone numbers (FR-51: multiple, at least one required at the form level)."""

    class Kind(models.TextChoices):
        MOBILE = "mobile"
        HOME = "home"
        WORK = "work"
        OTHER = "other"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="phones"
    )
    number = models.CharField(max_length=16, help_text="E.164, e.g. +12055551234")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.MOBILE)
    is_primary = models.BooleanField(default=False)

    class Meta:
        db_table = "accounts_user_phone"
        constraints = [
            models.UniqueConstraint(fields=["user", "number"], name="accounts_user_phone_uniq"),
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_primary=True),
                name="accounts_user_phone_one_primary",
            ),
            models.CheckConstraint(
                condition=Q(number__regex=E164_RE), name="accounts_user_phone_e164"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["mobile", "home", "work", "other"]),
                name="accounts_user_phone_kind",
            ),
        ]


class LoginEvent(models.Model):
    """Append-only login/logout/failed-login log (FR-63). Partitioned monthly on occurred_at.

    The real table is created by hand-written DDL in the migration (PARTITION BY RANGE,
    PRIMARY KEY (id, occurred_at)); Django treats `id` as the primary key for lookups.
    """

    class EventType(models.TextChoices):
        LOGIN = "login"
        LOGOUT = "logout"
        LOGIN_FAILED = "login_failed"

    id = models.BigAutoField(primary_key=True)
    occurred_at = models.DateTimeField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="login_events",
        help_text="Null for failed logins that matched no account.",
    )
    event_type = models.CharField(max_length=12, choices=EventType.choices)
    auth_method = models.CharField(max_length=20, help_text='e.g. "password", "google"')
    attempted_identifier = models.CharField(max_length=254, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")

    class Meta:
        db_table = "accounts_login_event"
        # Partitioned: DDL is hand-written in this app's migrations, not generated.
        managed = False


class PolicyDocument(models.Model):
    """A specific version of a policy users must agree to (FR-103)."""

    class Slug(models.TextChoices):
        PRIVACY_POLICY = "privacy-policy"
        DISCLAIMER = "disclaimer"
        TRADEMARKS = "trademarks"
        CODE_OF_CONDUCT = "code-of-conduct"

    slug = models.CharField(max_length=30, choices=Slug.choices)
    version = models.CharField(max_length=40, help_text="e.g. git short SHA or date")
    title = models.CharField(max_length=200)
    content_sha256 = models.CharField(max_length=64)
    effective_at = models.DateTimeField()
    is_current = models.BooleanField(default=False)

    class Meta:
        db_table = "accounts_policy_document"
        constraints = [
            models.UniqueConstraint(fields=["slug", "version"], name="accounts_policy_doc_uniq"),
            models.UniqueConstraint(
                fields=["slug"],
                condition=Q(is_current=True),
                name="accounts_policy_doc_one_current",
            ),
        ]


class PolicyAcceptance(models.Model):
    """Append-only record of a user agreeing to a policy version (FR-104)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="policy_acceptances"
    )
    document = models.ForeignKey(PolicyDocument, on_delete=models.PROTECT, related_name="+")
    accepted_at = models.DateTimeField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")

    class Meta:
        db_table = "accounts_policy_acceptance"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "document"], name="accounts_policy_acceptance_uniq"
            ),
        ]


class UserSuspension(models.Model):
    """Suspensions and bans (FR-109; owner decisions 2026-12-07, apps.accounts.suspension).
    The live switch is User.is_active. Moderators suspend for 48 hours at most; only
    administrators ban, or suspend without an end. An open row whose expires_at has passed
    is lifted by a once-a-minute job (lifted_by empty = ended on its own)."""

    class Kind(models.TextChoices):
        SUSPEND = "suspend", "Suspension"
        BAN = "ban", "Ban / lock"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="suspensions"
    )
    kind = models.CharField(max_length=7, choices=Kind.choices, default=Kind.SUSPEND)
    reason = models.TextField()
    suspended_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True, help_text="Empty: until lifted")
    suspended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    lifted_at = models.DateTimeField(null=True, blank=True)
    lifted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        db_table = "accounts_user_suspension"
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(lifted_at__isnull=True),
                name="accounts_user_suspension_one_open",
            ),
            models.CheckConstraint(
                condition=Q(lifted_at__isnull=True) | Q(lifted_at__gte=models.F("suspended_at")),
                name="accounts_user_suspension_lift_after",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["suspend", "ban"]), name="accounts_user_suspension_kind"
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=models.F("suspended_at")),
                name="accounts_user_suspension_expires_after",
            ),
        ]
        indexes = [
            # The expiry job: open suspensions with an end.
            models.Index(
                fields=["expires_at"],
                condition=Q(lifted_at__isnull=True, expires_at__isnull=False),
                name="accounts_susp_open_expiry_idx",
            ),
        ]


class UserRemoval(models.Model):
    """An administrator removed an account (FR-102, FR-109). Deliberately holds nothing about
    the person: no name, email or user FK, only the former numeric id and what was done."""

    class Reason(models.TextChoices):
        UNDER_13 = "under_13", "Under 13 (COPPA)"
        OTHER = "other", "Other"

    class Mode(models.TextChoices):
        DELETE = "delete", "Deleted the account and everything it submitted"
        ANONYMIZE = "anonymize", "Erased personal details; kept reports without a name"

    former_user_id = models.PositiveIntegerField()
    reason = models.CharField(max_length=10, choices=Reason.choices)
    mode = models.CharField(max_length=10, choices=Mode.choices)
    note = models.TextField(blank=True, default="")
    removed_at = models.DateTimeField()
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reports_deleted = models.PositiveIntegerField(default=0)
    reports_anonymized = models.PositiveIntegerField(default=0)
    slack_deleted = models.PositiveIntegerField(default=0)
    slack_left = models.PositiveIntegerField(
        default=0, help_text="Slack posts that couldn't be deleted automatically (webhook mode)"
    )

    class Meta:
        db_table = "accounts_user_removal"
        ordering = ["-removed_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__in=["under_13", "other"]),
                name="accounts_user_removal_reason",
            ),
            models.CheckConstraint(
                condition=Q(mode__in=["delete", "anonymize"]),
                name="accounts_user_removal_mode",
            ),
            # Under 13 always means delete everything (COPPA).
            models.CheckConstraint(
                condition=~Q(reason="under_13") | Q(mode="delete"),
                name="accounts_user_removal_under_13_deletes",
            ),
        ]

    def __str__(self):
        return f"Removal of user #{self.former_user_id} ({self.get_reason_display()})"


class UserPresence(models.Model):
    """A person's status and live tracking (FR-85; owner decisions 2026-12-07/08).

    status is what they're doing, set on the map. tracking is live tracking (the device's
    position followed and recorded, at most once a minute): started by a moving status, the
    Start button, or at sign-in, and stopped at will. location / located_at is the latest
    recorded position; it ages on the map (green < 5 min, yellow < 15, red < 1 h, gray after)
    until age_out_minutes, then isn't shown. Every recorded position also goes to
    LocationFix, kept history_days (None: the site's limit)."""

    class Status(models.TextChoices):
        OFFLINE = "offline", "Offline"
        IN_SERVICE = "in_service", "In service (travelling)"
        RESPONDING = "responding", "Responding"
        ON_SITE = "on_site", "On site"
        MOBILE = "mobile", "Mobile"
        HOME = "home", "Home"
        WORK = "work", "Work"
        ULS = "uls", "ULS address"

    class AtSignIn(models.TextChoices):
        ASK = "ask", "Ask me"
        START = "start", "Start live tracking"
        OFF = "off", "Don't track"

    # Statuses that start live tracking when chosen.
    MOVING = ("responding", "on_site", "mobile")
    AGE_OUT_CHOICES = [15, 30, 60, 120, 240, 480, 1440]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True,
        related_name="presence",
    )  # fmt: skip
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OFFLINE)
    tracking = models.BooleanField(default=False, help_text="Live tracking on")
    at_sign_in = models.CharField(max_length=5, choices=AtSignIn.choices, default=AtSignIn.ASK)
    age_out_minutes = models.PositiveSmallIntegerField(default=60)
    history_days = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Empty: the site's limit"
    )
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    located_at = models.DateTimeField(null=True, blank=True)
    # Where `location` came from: "" their device (or saved place), "aprs" their APRS
    # station (FR-174).
    source = models.CharField(max_length=4, blank=True, default="")
    # APRS as live location (FR-174): their own callsign's positions, heard by the APRS
    # monitor, go into the live dot and history, even while signed out. aprs_ssids: which
    # SSIDs, e.g. "7,9" (0 = no SSID); empty = any.
    aprs_live = models.BooleanField(default=False)
    aprs_ssids = models.CharField(max_length=40, blank=True, default="")
    # APRS messages (FR-176): to / from / both their stations (the SSIDs above), or off.
    aprs_messages = models.CharField(max_length=4, blank=True, default="off")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_user_presence"
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    status__in=[
                        "offline",
                        "in_service",
                        "responding",
                        "on_site",
                        "mobile",
                        "home",
                        "work",
                        "uls",
                    ]
                ),
                name="accounts_user_presence_status",
            ),  # fmt: skip
            models.CheckConstraint(
                condition=Q(at_sign_in__in=["ask", "start", "off"]),
                name="accounts_user_presence_at_sign_in",
            ),
            models.CheckConstraint(
                condition=Q(age_out_minutes__in=[15, 30, 60, 120, 240, 480, 1440]),
                name="accounts_user_presence_age_out",
            ),
            models.CheckConstraint(
                condition=Q(history_days__isnull=True) | Q(history_days__gte=5),
                name="accounts_user_presence_history_min",
            ),
            models.CheckConstraint(
                condition=Q(location__isnull=True) | Q(located_at__isnull=False),
                name="accounts_user_presence_located_at",
            ),
        ]


class LocationFix(models.Model):
    """One recorded live-tracking position (owner decision 2026-12-08): the trail. Kept the
    person's history_days (5 to the site's limit, default the limit), then deleted by a
    daily job; deleted with the account on removal. Who may see it: apps.accounts.trail."""

    id = models.BigAutoField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+", db_index=False
    )
    at = models.DateTimeField()
    location = gis.PointField(srid=4326, spatial_index=False)
    accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, blank=True, default="")
    # "" their own device (or saved place); "ncs": net control pinned them on a net's map
    # (owner request 2026-12-10); "aprs": their APRS station (FR-174).
    source = models.CharField(max_length=4, blank=True, default="")

    class Meta:
        db_table = "accounts_location_fix"
        indexes = [models.Index(fields=["user", "at"], name="accounts_location_fix_user_at")]


class CallsignAuthority(AuditModel):
    """Who may operate as an amateur callsign that isn't their own (owner decision
    2026-12-08), e.g. a club or NWS office callsign: NZ2O may act as K4NWS between two dates.

    An administrator or the callsign's trustee keeps the list. ``mode`` says what the list
    means: *allow* (only the people listed, while their dates are current) or *deny*
    (anyone with an amateur callsign of their own, except the people listed while their
    dates are current). The person whose own callsign it is, and the trustee, may always
    use it; backup trustees help keep the list. GMRS and chat nets don't use this (GMRS
    unit numbers are self-declared)."""

    class Mode(models.TextChoices):
        ALLOW = "allow", "Allow list: only the people listed"
        DENY = "deny", "Deny list: everyone except the people listed"

    callsign = models.CharField(max_length=10)
    mode = models.CharField(max_length=5, choices=Mode.choices, default=Mode.ALLOW)
    trustee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="trusteeships",
    )
    # Backup trustees (owner request 2026-12-08): the trustee delegates keeping the list.
    # They add, end and change entries like the trustee, but don't get to use the callsign
    # or change who the trustees are, unless they're on the list.
    backup_trustees = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="backup_trusteeships",
        db_table="accounts_callsign_authority_backup",
    )  # fmt: skip
    notes = models.TextField(blank=True, default="")

    class Meta:
        db_table = "accounts_callsign_authority"
        ordering = ["callsign"]
        constraints = [
            models.UniqueConstraint(Upper("callsign"), name="accounts_callsign_authority_uniq"),
            models.CheckConstraint(
                condition=Q(callsign__regex=CALLSIGN_RE),
                name="accounts_callsign_authority_format",
            ),
            models.CheckConstraint(
                condition=Q(mode__in=["allow", "deny"]), name="accounts_callsign_authority_mode"
            ),
        ]

    def __str__(self):
        return self.callsign


class CallsignAuthorization(AuditModel):
    """One person on a callsign's list, from ``starts_on`` to ``ends_on`` (inclusive; no end
    date = until removed). On an allow list they may use the callsign then; on a deny list
    they may not."""

    id = models.BigAutoField(primary_key=True)
    authority = models.ForeignKey(
        CallsignAuthority, on_delete=models.CASCADE, related_name="entries"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="callsign_entries"
    )
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "accounts_callsign_authorization"
        ordering = ["authority", "starts_on"]
        indexes = [models.Index(fields=["user", "authority"], name="accounts_callsign_auth_user")]
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_on__isnull=True) | Q(ends_on__gte=models.F("starts_on")),
                name="accounts_callsign_authorization_dates",
            ),
        ]

    def current(self, on):
        return self.starts_on <= on and (self.ends_on is None or on <= self.ends_on)


class Avatar(models.Model):
    """One profile photo of a person's (FR-94, FR-95, FR-180): their upload, or a copy of
    their Slack or Google sign-in photo. A square JPEG in MEDIA_ROOT/avatars; at most one per
    source. Which one shows: apps.accounts.avatars.pick."""

    class Source(models.TextChoices):
        UPLOAD = "upload", "Uploaded"
        SLACK = "slack", "Slack"
        GOOGLE = "google", "Google"

    id = models.BigAutoField(primary_key=True)
    # No index of its own: the unique (user, source) index leads with user.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="avatars", db_index=False
    )
    source = models.CharField(max_length=10, choices=Source.choices)
    file_name = models.CharField(max_length=200)
    # Sign-in photos: the link copied, so a sign-in with the same photo doesn't copy it again.
    source_url = models.CharField(max_length=1000, blank=True, default="")
    size_bytes = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_avatar"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "source"], name="accounts_avatar_user_source_uniq"
            ),
        ]

    @property
    def version(self):
        return int(self.updated_at.timestamp()) if self.updated_at else 0


class DistressCall(models.Model):
    """A distress call (FR-163 to FR-166; owner request 2026-12-13): PAN-PAN (urgent, no
    immediate danger to life) or MAYDAY (grave and imminent danger to life), raised by a
    signed-in person from the top bar. While open it puts them on the map with an emergency
    marker (following their live position) and is posted to Slack; they close it with a
    reason. Every call and its closing are kept as a record."""

    class Kind(models.TextChoices):
        PAN = "pan", "PAN-PAN"
        MAYDAY = "mayday", "MAYDAY"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="distress_calls",
        db_index=False,  # accounts_distress_user covers it
    )
    kind = models.CharField(max_length=6, choices=Kind.choices)
    reason = models.CharField(max_length=500, blank=True, default="")
    raised_at = models.DateTimeField()
    # Where they were: their live position, else their Home place or ZIP centre (FR-164).
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    location_source = models.CharField(max_length=10, blank=True, default="")
    located_at = models.DateTimeField(null=True, blank=True)
    updates = models.JSONField(default=list, blank=True)  # [{"at", "text"}] sent while open
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=500, blank=True, default="")
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )  # fmt: skip
    slack_channel = models.CharField(max_length=32, blank=True, default="")
    slack_ts = models.CharField(max_length=32, blank=True, default="")
    slack_posted_at = models.DateTimeField(null=True, blank=True)  # last position update

    class Meta:
        db_table = "accounts_distress_call"
        ordering = ["-raised_at"]
        indexes = [
            models.Index(fields=["user", "-raised_at"], name="accounts_distress_user"),
            models.Index(
                fields=["raised_at"],
                name="accounts_distress_open",
                condition=Q(cancelled_at__isnull=True),
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["pan", "mayday"]), name="accounts_distress_kind"
            ),
            # One open call per person.
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(cancelled_at__isnull=True),
                name="accounts_distress_one_open",
            ),
            models.CheckConstraint(
                condition=Q(cancelled_at__isnull=True) | ~Q(cancel_reason=""),
                name="accounts_distress_cancel_reason",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} from {self.user}"

    @property
    def is_open(self):
        return self.cancelled_at is None
