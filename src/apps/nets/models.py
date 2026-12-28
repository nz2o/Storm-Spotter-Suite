"""Amateur radio weather nets (MVP2): the net, its NCS, roster, log, report queue and
checklist (FR-11, 13-16, 52, 53, 67, 125-130). Words follow docs/terminology.md: a net is
*activated* and *secured*; stations *check in* and *check out*; the *net log* is the
ICS 214-style activity record.

At most one net is active at a time (owner decision 2026-12-01); a partial unique index
enforces it, which is also what makes "first person to start a net wins" safe.
"""

from django.conf import settings
from django.contrib.gis.db import models as gis
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.db.models.functions import Coalesce, Upper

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

    class Via(models.TextChoices):
        NONE = "", "—"
        NET = "net", "Net check-in"
        APRS = "aprs", "APRS"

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
    # Last used (FR-62): the newest of a check-in to a net on it and an APRS station nearby
    # beaconing its frequency (apps.nets.lastused); how it was seen, and by whom.
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_used_via = models.CharField(max_length=4, choices=Via.choices, blank=True, default="")
    last_used_by = models.CharField(max_length=150, blank=True, default="")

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
            models.CheckConstraint(
                condition=Q(last_used_via__in=["", "net", "aprs"]),
                name="nets_repeater_last_used_via",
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
        if self.tone_label:
            parts.append(self.tone_label)
        return " · ".join(parts)

    @property
    def tone_label(self):
        if self.tone_type == "ctcss":
            return f"PL {self.tone}"
        if self.tone_type == "dcs":
            return f"DCS {self.tone}"
        return ""


class NetType(AuditModel):
    """What kind of net it is: check-in, weather, training, emergency, traffic, NTS...
    (owner request 2026-12-08). Administrators edit the list."""

    code = models.SlugField(max_length=30, unique=True)
    label = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)
    sort = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "nets_net_type"
        ordering = ["sort", "label"]

    def __str__(self):
        return self.label


class Net(AuditModel):
    class Status(models.TextChoices):
        """Active: running on the air. Standby: open but not running, e.g. during a watch,
        until net control makes it active (owner request 2026-12-08); stations can still
        check in and reports still join it. Secured: closed. Cancelled: closed without
        running, when no one checked in or no one took NCS (owner request 2026-12-10)."""

        ACTIVE = "active", "Active"
        STANDBY = "standby", "Standby"
        WAITING = "waiting", "Waiting for NCS"
        SECURED = "secured", "Secured"
        CANCELLED = "cancelled", "Cancelled"

    # Waiting for NCS (owner request 2026-12-08): a scheduled net that came due opens with no
    # NCS; whoever may start a net can take NCS, which makes it active.
    OPEN = ("active", "standby", "waiting")

    class Service(models.TextChoices):
        """How the net is held (owner request 2026-12-08). It decides what identifies a
        station: an amateur callsign, a GMRS callsign (with unit number), or, on a chat
        net, the person's display name."""

        AMATEUR = "amateur", "Amateur radio"
        GMRS = "gmrs", "GMRS"
        CHAT = "chat", "Chat"

    name = models.CharField(max_length=150)
    service = models.CharField(max_length=8, choices=Service.choices, default=Service.AMATEUR)
    net_type = models.ForeignKey(
        NetType, on_delete=models.PROTECT, null=True, blank=True, related_name="nets",
        verbose_name="type",
    )  # fmt: skip
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, null=True, blank=True, related_name="nets"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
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
    # The frequency the net is on now (net control marks it; a QSY moves it). The repeater
    # is set when the frequency is one of the site's repeaters.
    frequency_mhz = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)
    frequency_repeater = models.ForeignKey(
        Repeater, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # The schedule it was opened from, if any (owner request 2026-12-08).
    schedule = models.ForeignKey(
        "NetSchedule", on_delete=models.SET_NULL, null=True, blank=True, related_name="nets"
    )
    # A GMRS net is on a channel (1–22, or 15R–22R through a repeater); frequency_mhz then
    # holds the channel's output frequency (owner request 2026-12-08).
    channel = models.CharField(max_length=3, blank=True, default="")

    class Meta:
        db_table = "nets_net"
        ordering = ["-activated_at"]
        constraints = [
            # At most one open net (active, standby or waiting for an NCS) per organization,
            # and one with no organization (owner request 2026-12-10).
            models.UniqueConstraint(
                Coalesce("organization", models.Value(0)),
                condition=Q(status__in=["active", "standby", "waiting"]),
                name="nets_net_one_open_per_org",
            ),  # fmt: skip
            models.CheckConstraint(
                condition=Q(status__in=["active", "standby", "waiting", "secured", "cancelled"]),
                name="nets_net_status",
            ),
            models.CheckConstraint(
                condition=Q(channel="") | Q(service="gmrs"), name="nets_net_channel_gmrs"
            ),
            models.CheckConstraint(
                condition=Q(service__in=["amateur", "gmrs", "chat"]), name="nets_net_service"
            ),
            models.CheckConstraint(
                condition=Q(frequency_mhz__isnull=True)
                | (Q(frequency_mhz__gte=1) & Q(frequency_mhz__lt=3000)),
                name="nets_net_frequency_range",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=["active", "standby", "waiting"]) & Q(secured_at__isnull=True)
                )
                | (Q(status__in=["secured", "cancelled"]) & Q(secured_at__isnull=False)),
                name="nets_net_secured_at",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_active(self):
        """Running on the air (not standby, not secured)."""
        return self.status == self.Status.ACTIVE

    @property
    def is_open(self):
        """Active or standby: not secured."""
        return self.status in self.OPEN

    @property
    def is_cancelled(self):
        return self.status == self.Status.CANCELLED

    @property
    def is_standby(self):
        return self.status == self.Status.STANDBY

    @property
    def is_waiting(self):
        return self.status == self.Status.WAITING

    @property
    def frequency_label(self):
        """ "146.8800 MHz · W4SHL · −600 kHz · PL 88.5", or "" when none is marked. GMRS:
        "Channel 18R · 462.6250 MHz · WRQB638 · PL 141.3". On another net, a GMRS channel's
        frequency (net control typed "ch 7") says so: "462.7125 MHz · GMRS channel 7"."""
        if self.channel:
            from .gmrs import label

            text = label(self.channel)
            r = self.frequency_repeater
            if r is not None and r.frequency_mhz == self.frequency_mhz:
                text += f" · {r.callsign}" + (f" · {r.tone_label}" if r.tone_label else "")
            return text
        if self.frequency_mhz is None:
            return ""
        r = self.frequency_repeater
        if r is not None and r.frequency_mhz == self.frequency_mhz:
            return r.summary.replace(" MHz", f" MHz · {r.callsign}", 1)
        from .gmrs import for_frequency

        channel = for_frequency(self.frequency_mhz)
        return f"{self.frequency_mhz:.4f} MHz" + (f" · GMRS channel {channel}" if channel else "")

    @property
    def is_chat(self):
        return self.service == self.Service.CHAT

    def current_shift(self):
        return self.shifts.filter(ended_at__isnull=True).select_related("user").first()


class NetSchedule(AuditModel):
    """A scheduled net, once or recurring (owner request 2026-12-08). Times are wall-clock
    in ``time_zone``, so "Tuesdays 19:30" stays 19:30 across daylight saving. At the start
    time the net opens by itself waiting for an NCS (default), or on standby with the
    planned NCS, or is only listed as starting with a one-click Open (``at_start``). An
    optional Slack reminder goes to a relay stream's channel ``remind_minutes`` before.
    Kept by administrators and Net Managers (or, when there are no Net Managers, the Net
    control role); see apps.nets.schedules."""

    class Recurrence(models.TextChoices):
        NONE = "none", "Once"
        DAILY = "daily", "Daily"
        WEEKLY = "weekly", "Weekly, on chosen days"
        MONTHLY_DATE = "monthly_date", "Monthly, on the same date"
        MONTHLY_WEEKDAY = "monthly_weekday", "Monthly, on the same weekday (e.g. 2nd Thursday)"

    class AtStart(models.TextChoices):
        WAITING = "waiting", "Open it waiting for an NCS (anyone who may start a net takes it)"
        STANDBY = "standby", "Open it on standby with the planned NCS (else waiting for an NCS)"
        LIST = "list", "Only list it as starting, with an Open button"

    name = models.CharField(max_length=150)
    service = models.CharField(
        max_length=8, choices=Net.Service.choices, default=Net.Service.AMATEUR
    )
    net_type = models.ForeignKey(NetType, on_delete=models.PROTECT, related_name="schedules")
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    offices = models.ManyToManyField("alerts.Office", related_name="+", blank=True)
    repeaters = models.ManyToManyField(Repeater, related_name="+", blank=True)
    notes = models.TextField(blank=True, default="")
    ncs = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name="planned NCS",
    )  # fmt: skip
    ncs_callsign = models.CharField(
        "operating as", max_length=150, blank=True, default="",
        help_text="Blank: the NCS's own callsign for the service",
    )  # fmt: skip
    time_zone = models.CharField(max_length=40, default="America/Chicago")
    start_date = models.DateField(help_text="The first (or only) date")
    start_time = models.TimeField()
    duration_minutes = models.PositiveSmallIntegerField(default=60)
    recurrence = models.CharField(
        max_length=16, choices=Recurrence.choices, default=Recurrence.NONE
    )
    # Weekly: 0 = Monday … 6 = Sunday. Monthly by weekday: 1–4, or -1 for the last.
    weekdays = ArrayField(models.PositiveSmallIntegerField(), default=list, blank=True)
    month_week = models.SmallIntegerField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True, help_text="No more after this date")
    at_start = models.CharField(max_length=8, choices=AtStart.choices, default=AtStart.WAITING)
    remind_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    remind_stream = models.ForeignKey(
        "slack.RelayStream", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    is_active = models.BooleanField(default=True)
    last_opened_for = models.DateTimeField(null=True, blank=True)
    last_reminded_for = models.DateTimeField(null=True, blank=True)
    # Occurrences (their start times) cancelled ahead: not opened, no reminder.
    cancelled_for = ArrayField(models.DateTimeField(), default=list, blank=True)
    last_error = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        db_table = "nets_schedule"
        ordering = ["start_time", "name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    recurrence__in=["none", "daily", "weekly", "monthly_date", "monthly_weekday"]
                ),
                name="nets_schedule_recurrence",
            ),  # fmt: skip
            models.CheckConstraint(
                condition=Q(at_start__in=["waiting", "standby", "list"]),
                name="nets_schedule_at_start",
            ),
            models.CheckConstraint(
                condition=Q(service__in=["amateur", "gmrs", "chat"]),
                name="nets_schedule_service",
            ),
            models.CheckConstraint(
                condition=Q(month_week__isnull=True) | Q(month_week__in=[1, 2, 3, 4, -1]),
                name="nets_schedule_month_week",
            ),
            models.CheckConstraint(
                condition=Q(duration_minutes__gte=5) & Q(duration_minutes__lte=1440),
                name="nets_schedule_duration",
            ),
            models.CheckConstraint(
                condition=Q(ends_on__isnull=True) | Q(ends_on__gte=models.F("start_date")),
                name="nets_schedule_ends_on",
            ),
        ]

    def __str__(self):
        return self.name


class NcsShift(models.Model):
    """Who was net control station (NCS), when. One open shift per active net. ``user`` is
    the person; ``callsign`` what they operated as (their own, one they're authorized for,
    a GMRS callsign, or on a chat net their display name; owner decision 2026-12-08)."""

    class How(models.TextChoices):
        ACTIVATED = "activated", "Activated the net"
        TOOK_OVER = "took_over", "Took over"
        CLAIMED = "claimed", "Took NCS of a net waiting for one"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="shifts")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    callsign = models.CharField(max_length=150)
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
                condition=Q(how__in=["activated", "took_over", "claimed"]),
                name="nets_ncs_shift_how",
            ),
        ]


class Station(models.Model):
    """One check-in of a station on a net's roster (FR-126). On a chat net there's no
    callsign: the station is the person's name (owner decision 2026-12-08)."""

    class Status(models.TextChoices):
        MOBILE = "mobile", "Mobile"
        FIXED = "fixed", "Fixed"
        STANDBY = "standby", "Standby"
        # Owner request 2026-12-27: portable (set up away from home) and short time (checking
        # in for a moment, leaving soon).
        PORTABLE = "portable", "Portable"
        SHORT_TIME = "short", "Short time"

    class Telemetry(models.TextChoices):
        """A mobile station sending its position (owner decision 2026-12-02; for later use)."""

        NONE = "", "None"
        APRS = "aprs", "APRS"
        SPOTTER_NETWORK = "spotter_network", "SpotterNetwork"

    class LocationSource(models.TextChoices):
        NONE = "", "None"
        GEOCODED = "geocoded", "Looked up from the place typed"
        PINNED = "pinned", "Pinned on the map"
        PREVIOUS = "previous", "Last known location"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="stations")
    callsign = models.CharField(max_length=10, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    name = models.CharField(max_length=150, blank=True, default="")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.FIXED)
    location_text = models.CharField(max_length=200, blank=True, default="")
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    location_source = models.CharField(
        max_length=10, choices=LocationSource.choices, blank=True, default=""
    )
    telemetry = models.CharField(max_length=16, choices=Telemetry.choices, blank=True, default="")
    # Travelling (owner request 2026-12-08): the station told net control it's departing for
    # somewhere, until it says it has arrived (or checks out).
    en_route_to = models.CharField(max_length=200, blank=True, default="")
    en_route_since = models.DateTimeField(null=True, blank=True)
    en_route_eta = models.DateTimeField(null=True, blank=True)
    # Off net frequency (owner request 2026-12-12): the station said it's moving to another
    # frequency or channel (to work something, or just listening elsewhere), until it says
    # it's back. off_freq_mhz: the frequency, when what they gave was one.
    off_freq_to = models.CharField(max_length=200, blank=True, default="")
    off_freq_mhz = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)
    off_freq_since = models.DateTimeField(null=True, blank=True)
    checked_in_at = models.DateTimeField()
    checked_out_at = models.DateTimeField(null=True, blank=True)
    # They checked themselves in with the net's check-in link (owner request 2026-12-10):
    # by name, not on the air (on a radio net, "online").
    online = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        db_table = "nets_station"
        constraints = [
            models.UniqueConstraint(
                fields=["net", "callsign"],
                condition=Q(checked_out_at__isnull=True) & ~Q(callsign=""),
                name="nets_station_one_open_checkin",
            ),
            models.UniqueConstraint(
                "net",
                Upper("name"),
                condition=Q(checked_out_at__isnull=True, callsign=""),
                name="nets_station_one_open_name",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["mobile", "fixed", "standby", "portable", "short"]),
                name="nets_station_status",
            ),
            models.CheckConstraint(
                condition=Q(callsign__regex=CALLSIGN_RE) | (Q(callsign="") & ~Q(name="")),
                name="nets_station_callsign_format",
            ),
            models.CheckConstraint(
                condition=Q(telemetry="")
                | Q(status="mobile", telemetry__in=["aprs", "spotter_network"]),
                name="nets_station_telemetry_mobile",
            ),
            models.CheckConstraint(
                condition=Q(location_source__in=["", "geocoded", "pinned", "previous"]),
                name="nets_station_location_source",
            ),
            models.CheckConstraint(
                condition=(
                    Q(en_route_to="")
                    & Q(en_route_since__isnull=True)
                    & Q(en_route_eta__isnull=True)
                )
                | (~Q(en_route_to="") & Q(en_route_since__isnull=False)),
                name="nets_station_en_route",
            ),  # fmt: skip
            models.CheckConstraint(
                condition=(
                    Q(off_freq_to="")
                    & Q(off_freq_since__isnull=True)
                    & Q(off_freq_mhz__isnull=True)
                )
                | (~Q(off_freq_to="") & Q(off_freq_since__isnull=False)),
                name="nets_station_off_freq",
            ),  # fmt: skip
        ]
        indexes = [models.Index(fields=["net", "checked_in_at"], name="nets_station_net_idx")]

    @property
    def label(self):
        """The callsign, or on a chat net the name."""
        return self.callsign or self.name

    @property
    def kind(self):
        return kind_of(self.status, self.telemetry)

    @property
    def kind_label(self):
        return STATION_KINDS[self.kind][2]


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
    "station_id",
    "frequency",
    "report_edited",
    "departing",
    "arrived",
    "standby",
    "resumed",
    "cancelled",
    "off_frequency",
    "on_frequency",
    "key_point",
]


# What net control picks at check-in: (status, telemetry, label, short label, keys typed
# after a callsign in the check-in box).
STATION_KINDS = {
    "mobile": ("mobile", "", "Mobile", "M", ("m",)),
    "mobile_aprs": ("mobile", "aprs", "Mobile + APRS", "M+APRS", ("ma", "aprs")),
    "mobile_sn": ("mobile", "spotter_network", "Mobile + SpotterNetwork", "M+SN", ("ms", "sn")),
    "fixed": ("fixed", "", "Fixed", "F", ("f",)),
    "standby": ("standby", "", "Standby", "SB", ("s", "sb")),
    "portable": ("portable", "", "Portable", "P", ("p", "port")),
    # Not "st": a place typed after the callsign may start with "St" (St Clair).
    "short": ("short", "", "Short time", "ST", ("sh", "short")),
}
KIND_KEYS = {key: kind for kind, row in STATION_KINDS.items() for key in row[4]}


def kind_of(status, telemetry):
    for kind, row in STATION_KINDS.items():
        if row[0] == status and row[1] == (telemetry or ""):
            return kind
    return status if status in STATION_KINDS else "fixed"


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
        STATION_ID = "station_id", "Station ID"
        FREQUENCY = "frequency", "Frequency"
        REPORT_EDITED = "report_edited", "Storm report edited by its sender"
        DEPARTING = "departing", "Departing"
        ARRIVED = "arrived", "Arrived"
        STANDBY = "standby", "Net on standby"
        RESUMED = "resumed", "Net active"
        CANCELLED = "cancelled", "Net cancelled"
        OFF_FREQUENCY = "off_frequency", "Off net frequency"
        ON_FREQUENCY = "on_frequency", "Back on net frequency"
        KEY_POINT = "key_point", "Key point"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="log")
    at = models.DateTimeField()
    kind = models.CharField(max_length=20, choices=Kind.choices)
    # The station's callsign, or its name on a chat net.
    station_callsign = models.CharField(max_length=150, blank=True, default="")
    # Traffic: the station it's for (optional; owner request 2026-12-10).
    to_station = models.CharField(max_length=150, blank=True, default="")
    # A note or traffic placed on the net map by net control: pinned, or a place typed
    # (looked up; approximate) (owner request 2026-12-10).
    location = gis.PointField(srid=4326, null=True, blank=True)
    location_text = models.CharField(max_length=200, blank=True, default="")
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
    """Why net control didn't relay a report (FR-67), or rejected it (owner decision
    2026-12-02); administrators edit both lists."""

    class For(models.TextChoices):
        NOT_RELAYED = "not_relayed", "Not relayed"
        REJECTED = "rejected", "Rejected"

    code = models.SlugField(max_length=30, unique=True)
    applies_to = models.CharField(
        "for", max_length=11, choices=For.choices, default=For.NOT_RELAYED
    )
    label = models.CharField(max_length=100)
    note_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "nets_disposition_reason"
        ordering = ["applies_to", "sort", "label"]
        constraints = [
            models.CheckConstraint(
                condition=Q(applies_to__in=["not_relayed", "rejected"]),
                name="nets_disposition_reason_applies_to",
            ),
        ]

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
        REJECTED = "rejected", "Rejected"

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="queue")
    report = models.ForeignKey(
        "reports.SpotterReport", on_delete=models.CASCADE, related_name="net_entries"
    )
    added = models.CharField(max_length=6, choices=Added.choices)
    added_at = models.DateTimeField()
    added_by = models.ForeignKey(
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
                condition=Q(disposition__in=["", "relayed", "not_relayed", "rejected"]),
                name="nets_net_report_disposition",
            ),
            models.CheckConstraint(
                condition=~Q(disposition__in=["not_relayed", "rejected"]) | Q(reason__isnull=False),
                name="nets_net_report_reason_needed",
            ),
            models.CheckConstraint(
                condition=Q(disposition__in=["not_relayed", "rejected"]) | Q(reason__isnull=True),
                name="nets_net_report_reason_only_with_disposition",
            ),
        ]
        indexes = [models.Index(fields=["net", "-added_at"], name="nets_net_report_net_idx")]

    @property
    def state(self):
        return self.disposition or "new"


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


# ICS facility types (NIMS ICS map symbols) for a net's key points (FR-17): (code, label,
# map badge text, colour).
KEY_POINT_KINDS = [
    ("icp", "Incident Command Post", "ICP", "#ef4444"),
    ("staging", "Staging Area", "S", "#f59e0b"),
    ("base", "Base", "B", "#a78bfa"),
    ("camp", "Camp", "C", "#34d399"),
    ("helibase", "Helibase", "H", "#60a5fa"),
    ("helispot", "Helispot", "H•", "#38bdf8"),
    ("eoc", "Emergency Operations Center", "EOC", "#f472b6"),
    ("shelter", "Shelter", "SH", "#22c55e"),
    ("medical", "Medical / triage", "+", "#fb7185"),
    ("rally", "Rally point", "R", "#fde047"),
    ("other", "Other", "★", "#e5e7eb"),
]
KEY_POINT_LABELS = {k: label for k, label, _, _ in KEY_POINT_KINDS}


class KeyPoint(models.Model):
    """A net's key point (FR-17; owner request 2026-12-16): an ICS post, staging area or other
    site, as a point or an area, set from an address or on the net map. Net control can move
    it (reset) or remove it; each change is a net log line. Removed ones are kept (removed_at)
    so the log and the net's record still make sense."""

    net = models.ForeignKey(Net, on_delete=models.CASCADE, related_name="key_points")
    kind = models.CharField(
        max_length=10, choices=[(k, label) for k, label, _, _ in KEY_POINT_KINDS]
    )
    name = models.CharField(max_length=80)
    notes = models.CharField(max_length=500, blank=True, default="")
    geom = gis.GeometryField(srid=4326, spatial_index=False)
    address = models.CharField(max_length=200, blank=True, default="")
    set_at = models.DateTimeField()
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "nets_key_point"
        ordering = ["kind", "name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=[k for k, _, _, _ in KEY_POINT_KINDS]),
                name="nets_key_point_kind",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def kind_label(self):
        return KEY_POINT_LABELS.get(self.kind, self.kind)

    @property
    def is_area(self):
        return self.geom.geom_type == "Polygon"


# --- Coordination districts (FR-76 to FR-78; owner request 2026-12-16) ----------------------
# Generic: each sponsoring organization carves the counties into its own districts (not
# modelled on any one organization's terms), and two organizations can carve the same counties
# differently. Within one organization a county is in at most one district.


class District(AuditModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="districts", db_index=False
    )
    name = models.CharField(max_length=80)
    code = models.CharField(max_length=20, blank=True, default="", help_text='e.g. "D3"')
    notes = models.TextField(blank=True, default="")
    color = models.CharField(max_length=7, default="#7cc4fa")
    is_active = models.BooleanField(default=True)
    sort = models.IntegerField(default=0)
    # The union of its counties' shapes, kept up to date when counties change (for the map).
    geom = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)

    class Meta:
        db_table = "nets_district"
        ordering = ["organization_id", "sort", "name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="nets_district_name"),
            models.CheckConstraint(
                condition=Q(color__regex=r"^#[0-9a-f]{6}$"), name="nets_district_color"
            ),
        ]

    def __str__(self):
        return self.name


class DistrictCounty(models.Model):
    """One county in a district. organization is the district's, kept here so a county can be
    in only one district per organization (a unique constraint)."""

    district = models.ForeignKey(
        District, on_delete=models.CASCADE, related_name="counties", db_index=False
    )
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="+",
        db_index=False,  # nets_district_county_one_per_org leads with it
    )  # fmt: skip
    # No index of its own (zones are never deleted; the unique constraint serves lookups).
    county = models.ForeignKey(
        "alerts.Zone", on_delete=models.PROTECT, related_name="+", db_column="county_ugc",
        db_index=False,
    )  # fmt: skip

    class Meta:
        db_table = "nets_district_county"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "county"], name="nets_district_county_one_per_org"
            ),
        ]
        indexes = [models.Index(fields=["district"], name="nets_district_county_district")]


class ContactMixin:
    """Who a coordinator or role is: a linked account, or a standalone contact; a vacant post
    may still name who covers it (the contact)."""

    @property
    def contact_name(self):
        """Who it is (or, for a vacant post, who covers it); "" for a vacant post with no one."""
        if self.user_id:
            return self.user.display_name
        return self.name + (f" ({self.callsign})" if self.callsign else "")

    @property
    def display_name(self):
        if self.vacant:
            who = self.contact_name
            return f"Vacant (contact: {who})" if who else "Vacant"
        return self.contact_name

    @property
    def contact_phone(self):
        if self.user_id:
            phone = self.user.phones.filter(is_primary=True).first()
            return phone.number if phone else ""
        return self.phone

    @property
    def contact_email(self):
        return self.user.email if self.user_id else self.email


class OrganizationRole(ContactMixin, models.Model):
    """An organization-level role (owner request 2026-12-16), with the organization's own title
    (e.g. "Section Emergency Coordinator", "Public information officer"): an account or a
    contact, or vacant (then whoever is named covers it)."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="roles")
    title = models.CharField(max_length=60)
    vacant = models.BooleanField(default=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
        related_name="organization_roles",
    )  # fmt: skip
    name = models.CharField(max_length=100, blank=True, default="")
    callsign = models.CharField(max_length=10, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    sort = models.IntegerField(default=0)

    class Meta:
        db_table = "nets_organization_role"
        ordering = ["organization_id", "sort", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(user__isnull=False) | ~Q(name="") | Q(vacant=True),
                name="nets_organization_role_who",
            ),
        ]

    def __str__(self):
        return f"{self.title}: {self.display_name}"


class DistrictCoordinator(ContactMixin, models.Model):
    """A district's coordinator (FR-78): a linked account, or a standalone contact (name,
    phone, email) for someone without one. With a county, that county's coordinator (one of
    the district's counties; owner request 2026-12-16)."""

    district = models.ForeignKey(District, on_delete=models.CASCADE, related_name="coordinators")
    county = models.ForeignKey(
        "alerts.Zone", on_delete=models.CASCADE, null=True, blank=True, related_name="+",
        db_column="county_ugc", db_index=False,  # read by district
    )  # fmt: skip
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
        related_name="district_roles",
    )  # fmt: skip
    title = models.CharField(max_length=60, default="Coordinator")  # e.g. "Assistant coordinator"
    # The post is vacant (owner request 2026-12-16). Who's filled in then (an account or a
    # contact) is who covers it further up the chain, and is still shown as the contact.
    vacant = models.BooleanField(default=False)
    name = models.CharField(max_length=100, blank=True, default="")
    callsign = models.CharField(max_length=10, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    sort = models.IntegerField(default=0)

    class Meta:
        db_table = "nets_district_coordinator"
        ordering = ["district_id", "sort", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(user__isnull=False) | ~Q(name="") | Q(vacant=True),
                name="nets_district_coord_who",
            ),
        ]

    def __str__(self):
        return self.display_name
