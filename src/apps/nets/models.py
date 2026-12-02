"""Amateur radio weather nets (MVP2): the net, its NCS, roster, log, report queue and
checklist (FR-11, 13-16, 52, 53, 67, 125-130). Words follow docs/terminology.md: a net is
*activated* and *secured*; stations *check in* and *check out*; the *net log* is the
ICS 214-style activity record.

At most one net is active at a time (owner decision 2026-12-01); a partial unique index
enforces it, which is also what makes "first person to start a net wins" safe.
"""

from django.conf import settings
from django.contrib.gis.db import models as gis
from django.db import models
from django.db.models import Q

from apps.accounts.models import CALLSIGN_RE
from apps.core.models import AuditModel


class Organization(AuditModel):
    """A sponsoring organization (club, ARES group, county EMA net...)."""

    name = models.CharField(max_length=150, unique=True)
    short_name = models.CharField(max_length=30, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "nets_organization"
        ordering = ["name"]

    def __str__(self):
        return self.short_name or self.name


class Repeater(AuditModel):
    """A repeater a net can use; also drawn on the map (FR-11)."""

    class ToneType(models.TextChoices):
        NONE = "none", "None"
        CTCSS = "ctcss", "CTCSS (PL)"
        DCS = "dcs", "DCS"

    callsign = models.CharField(max_length=10)
    frequency_mhz = models.DecimalField(max_digits=8, decimal_places=4)
    offset_khz = models.IntegerField(default=0, help_text="e.g. -600 or +5000; 0 = simplex")
    tone_type = models.CharField(max_length=5, choices=ToneType.choices, default="none")
    tone = models.CharField(max_length=10, blank=True, default="", help_text='e.g. "88.5", "023"')
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    city = models.CharField(max_length=80, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, null=True, blank=True, related_name="repeaters"
    )
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "nets_repeater"
        ordering = ["callsign", "frequency_mhz"]
        constraints = [
            models.UniqueConstraint(
                fields=["callsign", "frequency_mhz"], name="nets_repeater_call_freq_uniq"
            ),
            models.CheckConstraint(
                condition=Q(tone_type__in=["none", "ctcss", "dcs"]), name="nets_repeater_tone_type"
            ),
            models.CheckConstraint(
                condition=Q(tone_type="none") | ~Q(tone=""), name="nets_repeater_tone_given"
            ),
            models.CheckConstraint(
                condition=Q(frequency_mhz__gte=1) & Q(frequency_mhz__lt=3000),
                name="nets_repeater_frequency_range",
            ),
            models.CheckConstraint(
                condition=Q(callsign__regex=CALLSIGN_RE), name="nets_repeater_callsign_format"
            ),
        ]

    def __str__(self):
        return f"{self.callsign} {self.frequency_mhz.normalize()}"

    @property
    def summary(self):
        """ "146.8800 −600 kHz · PL 88.5" style one-liner."""
        parts = [f"{self.frequency_mhz:.4f} MHz"]
        if self.offset_khz:
            parts.append(f"{'+' if self.offset_khz > 0 else '−'}{abs(self.offset_khz)} kHz")
        if self.tone_type == "ctcss":
            parts.append(f"PL {self.tone}")
        elif self.tone_type == "dcs":
            parts.append(f"DCS {self.tone}")
        return " · ".join(parts)


class Net(AuditModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        SECURED = "secured", "Secured"

    name = models.CharField(max_length=150)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, null=True, blank=True, related_name="nets"
    )
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE)
    activated_at = models.DateTimeField()
    # Nullable so removing an account (FR-102) can detach it; the log keeps the callsign.
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    secured_at = models.DateTimeField(null=True, blank=True)
    secured_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # The watch or warning that let someone without the Net control role start it.
    opened_under = models.ForeignKey(
        "alerts.Alert", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    offices = models.ManyToManyField(
        "alerts.Office", related_name="nets", help_text="The net's area: these CWAs."
    )
    repeaters = models.ManyToManyField(Repeater, related_name="nets", blank=True)
    notes = models.TextField(blank=True, default="")

    class Meta:
        db_table = "nets_net"
        ordering = ["-activated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["status"], condition=Q(status="active"), name="nets_net_one_active"
            ),
            models.CheckConstraint(
                condition=Q(status__in=["active", "secured"]), name="nets_net_status"
            ),
            models.CheckConstraint(
                condition=(Q(status="active") & Q(secured_at__isnull=True))
                | (Q(status="secured") & Q(secured_at__isnull=False)),
                name="nets_net_secured_at",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE

    def current_shift(self):
        return self.shifts.filter(ended_at__isnull=True).select_related("user").first()


class NcsShift(models.Model):
    """Who was net control station (NCS), when. One open shift per active net."""

    class How(models.TextChoices):
        ACTIVATED = "activated", "Activated the net"
        TOOK_OVER = "took_over", "Took over"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="shifts")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    callsign = models.CharField(max_length=10)
    how = models.CharField(max_length=10, choices=How.choices)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "nets_ncs_shift"
        constraints = [
            models.UniqueConstraint(
                fields=["net"], condition=Q(ended_at__isnull=True), name="nets_ncs_shift_one_open"
            ),
            models.CheckConstraint(
                condition=Q(how__in=["activated", "took_over"]), name="nets_ncs_shift_how"
            ),
        ]


class Station(models.Model):
    """One check-in of a station on a net's roster (FR-126)."""

    class Status(models.TextChoices):
        MOBILE = "mobile", "Mobile"
        FIXED = "fixed", "Fixed"
        STANDBY = "standby", "Standby"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="stations")
    callsign = models.CharField(max_length=10)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    name = models.CharField(max_length=150, blank=True, default="")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.FIXED)
    location_text = models.CharField(max_length=200, blank=True, default="")
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    checked_in_at = models.DateTimeField()
    checked_out_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        db_table = "nets_station"
        constraints = [
            models.UniqueConstraint(
                fields=["net", "callsign"],
                condition=Q(checked_out_at__isnull=True),
                name="nets_station_one_open_checkin",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["mobile", "fixed", "standby"]), name="nets_station_status"
            ),
            models.CheckConstraint(
                condition=Q(callsign__regex=CALLSIGN_RE), name="nets_station_callsign_format"
            ),
        ]
        indexes = [models.Index(fields=["net", "checked_in_at"], name="nets_station_net_idx")]


LOG_KINDS = [
    "activated",
    "secured",
    "ncs_change",
    "check_in",
    "check_out",
    "status",
    "note",
    "traffic",
    "report_received",
    "report_verified",
    "report_disposition",
    "checklist",
]


class LogEntry(models.Model):
    """One line of the net log (FR-53, FR-129). Append-only."""

    class Kind(models.TextChoices):
        ACTIVATED = "activated", "Net activated"
        SECURED = "secured", "Net secured"
        NCS_CHANGE = "ncs_change", "NCS change"
        CHECK_IN = "check_in", "Check in"
        CHECK_OUT = "check_out", "Check out"
        STATUS = "status", "Status"
        NOTE = "note", "Note"
        TRAFFIC = "traffic", "Traffic"
        REPORT_RECEIVED = "report_received", "Storm report received"
        REPORT_VERIFIED = "report_verified", "Storm report verified"
        REPORT_DISPOSITION = "report_disposition", "Storm report disposition"
        CHECKLIST = "checklist", "Checklist"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="log")
    at = models.DateTimeField()
    kind = models.CharField(max_length=20, choices=Kind.choices)
    station_callsign = models.CharField(max_length=10, blank=True, default="")
    text = models.TextField(blank=True, default="")
    report = models.ForeignKey(
        "reports.SpotterReport", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "nets_log_entry"
        ordering = ["-at", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=LOG_KINDS), name="nets_log_entry_kind"),
        ]
        indexes = [models.Index(fields=["net", "-at"], name="nets_log_entry_net_at_idx")]


class DispositionReason(AuditModel):
    """Why net control did not relay a report (FR-67); administrators edit the list."""

    code = models.SlugField(max_length=30, unique=True)
    label = models.CharField(max_length=100)
    note_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "nets_disposition_reason"
        ordering = ["sort", "label"]

    def __str__(self):
        return self.label


class NetReport(models.Model):
    """A storm report in a net's queue (FR-127) and what net control did with it (FR-67)."""

    class Added(models.TextChoices):
        AUTO = "auto", "Automatic (area and time)"
        MANUAL = "manual", "Added by net control"

    class Disposition(models.TextChoices):
        NONE = "", "Not yet"
        RELAYED = "relayed", "Relayed to NWS"
        NOT_RELAYED = "not_relayed", "Not relayed"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="queue")
    report = models.ForeignKey(
        "reports.SpotterReport", on_delete=models.CASCADE, related_name="net_entries"
    )
    added = models.CharField(max_length=6, choices=Added.choices)
    added_at = models.DateTimeField()
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    disposition = models.CharField(
        max_length=11, choices=Disposition.choices, blank=True, default=""
    )
    reason = models.ForeignKey(
        DispositionReason, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    disposition_note = models.CharField(max_length=500, blank=True, default="")
    disposition_at = models.DateTimeField(null=True, blank=True)
    disposition_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "nets_net_report"
        constraints = [
            models.UniqueConstraint(fields=["net", "report"], name="nets_net_report_uniq"),
            models.CheckConstraint(
                condition=Q(added__in=["auto", "manual"]), name="nets_net_report_added"
            ),
            models.CheckConstraint(
                condition=Q(disposition__in=["", "relayed", "not_relayed"]),
                name="nets_net_report_disposition",
            ),
            models.CheckConstraint(
                condition=Q(disposition="") | Q(verified_at__isnull=False),
                name="nets_net_report_verified_first",
            ),
            models.CheckConstraint(
                condition=~Q(disposition="not_relayed") | Q(reason__isnull=False),
                name="nets_net_report_reason_needed",
            ),
            models.CheckConstraint(
                condition=Q(disposition="not_relayed") | Q(reason__isnull=True),
                name="nets_net_report_reason_only_not_relayed",
            ),
        ]
        indexes = [models.Index(fields=["net", "-added_at"], name="nets_net_report_net_idx")]

    @property
    def state(self):
        if self.disposition:
            return self.disposition
        return "verified" if self.verified_at else "new"


class ChecklistTemplate(AuditModel):
    """Activation checklist (FR-128). One per organization; organization empty = the site
    default used when a net's organization has none."""

    name = models.CharField(max_length=100)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="checklists",
    )

    class Meta:
        db_table = "nets_checklist_template"
        constraints = [
            # One site default (organization NULL), and one per organization.
            models.UniqueConstraint(
                fields=["organization"],
                nulls_distinct=False,
                name="nets_checklist_template_one_per_org",
            ),
        ]

    def __str__(self):
        return self.name


class ChecklistTemplateItem(models.Model):
    template = models.ForeignKey(ChecklistTemplate, on_delete=models.CASCADE, related_name="items")
    label = models.CharField(max_length=200)
    sort = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "nets_checklist_template_item"
        ordering = ["sort", "id"]

    def __str__(self):
        return self.label


class Task(models.Model):
    """A checklist item on one net, copied from the template when the net is activated."""

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="tasks")
    label = models.CharField(max_length=200)
    sort = models.PositiveSmallIntegerField(default=0)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "nets_task"
        ordering = ["sort", "id"]
