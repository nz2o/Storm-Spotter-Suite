"""Spotter storm reports (FR-3, FR-46/47, FR-131/132)."""

import uuid

from django.conf import settings
from django.contrib.gis.db import models as gis
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GistIndex
from django.db import models
from django.db.models import Q

from apps.core.models import AuditModel

from .observations import CATEGORIES, KINDS, LOCATION_MODES, SOURCES

# Pin colours by hazard code: Slack report maps (FR-4) and the live map (FR-8).
HAZARD_PIN_COLORS = {
    "hail": "#00C000",
    "wind_damage": "#1E90FF",
    "flooding": "#00A0A0",
    "tornado_funnel": "#FF0000",
    "non_severe": "#A78BFA",
    "misc": "#F0A830",
}


def hazard_color(code):
    return HAZARD_PIN_COLORS.get(code, "#FF00FF")


class HazardType(models.Model):
    """Admin-editable list of reportable hazards (the mobile form's hazard buttons)."""

    code = models.SlugField(max_length=30, primary_key=True)
    label = models.CharField(max_length=60)
    magnitude_label = models.CharField(
        max_length=60, blank=True, default="", help_text='e.g. "Hail size"; blank = none'
    )
    magnitude_unit = models.CharField(
        max_length=10, blank=True, default="", help_text='"in", "mph"'
    )
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "reports_hazard_type"
        ordering = ["sort_order", "label"]

    def __str__(self):
        return self.label


class ReportIcon(AuditModel):
    """The map icon for a kind of observation, or for an exact combination of kinds
    (Config → Report icons). A kind with no row uses its built-in emoji
    (apps.reports.icons.DEFAULT_EMOJI). An emoji, or a small PNG (stored re-encoded, at
    most ICON_PX square), which wins when both are set."""

    kinds = ArrayField(models.CharField(max_length=30), help_text="Sorted observation kinds")
    emoji = models.CharField(max_length=32, blank=True, default="")
    image = models.BinaryField(null=True, blank=True)
    image_hash = models.CharField(max_length=16, blank=True, default="")

    class Meta:
        db_table = "reports_report_icon"
        constraints = [
            models.UniqueConstraint(fields=["kinds"], name="reports_report_icon_kinds"),
            models.CheckConstraint(
                condition=~Q(emoji="") | Q(image__isnull=False),
                name="reports_report_icon_has_icon",
            ),
            models.CheckConstraint(
                condition=Q(kinds__len__gte=1), name="reports_report_icon_has_kind"
            ),
        ]

    def __str__(self):
        return " + ".join(self.kinds)


class SpotterReport(AuditModel):
    """A storm report submitted by a spotter or net control.

    Registered users' reports publish immediately (FR-46); anonymous submissions wait in
    the moderation queue (FR-47). Submitters can never delete reports (FR-118).
    """

    class LocationSource(models.TextChoices):
        DEVICE = "device", "Device location"
        MAP_TAP = "map_tap", "Tapped on map"
        GEOCODED = "geocoded", "Geocoded from text"

    class Moderation(models.TextChoices):
        PUBLISHED = "published", "Published (registered user)"
        PENDING = "pending", "Pending moderation"
        APPROVED = "approved", "Approved by moderator"
        REJECTED = "rejected", "Rejected by moderator"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    # FR-132: the device generates this once per report and resends it on every retry,
    # so a report delivered twice is stored once.
    client_submission_id = models.UUIDField(null=True, blank=True, unique=True)

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="spotter_reports",
    )
    reporter_callsign = models.CharField(max_length=10, blank=True, default="")
    reporter_name = models.CharField(max_length=150, blank=True, default="")
    reporter_trained = models.BooleanField(
        default=False, help_text="Sender was marked a trained spotter when they sent it"
    )
    reporter_contact = models.CharField(
        max_length=254, blank=True, default="", help_text="Anonymous submitters only"
    )

    # Where the report came from (who saw it / how the reporter heard). Third parties'
    # names and phones are stored but never posted to Slack or shown publicly.
    source = models.CharField(max_length=10, default="self")
    source_name = models.CharField(max_length=150, blank=True, default="")
    source_callsign = models.CharField(max_length=10, blank=True, default="")
    source_phone = models.CharField(max_length=16, blank=True, default="")
    source_url = models.URLField(max_length=500, blank=True, default="")
    source_comment = models.CharField(max_length=500, blank=True, default="")

    category = models.CharField(max_length=10, default="severe")
    # Headline of the observations (map colour, public list, filter, Slack title).
    hazard = models.ForeignKey(HazardType, on_delete=models.PROTECT, related_name="+")
    magnitude = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    observed_at = models.DateTimeField()
    observed_tz = models.CharField(
        max_length=64, blank=True, default="", help_text="Time zone the reporter entered it in"
    )

    # One location method: a point (device / map) or text (cross streets / landmark) that is
    # geocoded after submission. A text location nothing matches has no point.
    location_mode = models.CharField(max_length=15, default="map_tap")
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    location_source = models.CharField(
        max_length=10, choices=LocationSource.choices, blank=True, default=""
    )
    location_accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    location_approximate = models.BooleanField(default=False)
    geocode_status = models.CharField(max_length=10, default="not_needed")
    location_street1 = models.CharField(max_length=100, blank=True, default="")
    location_street2 = models.CharField(max_length=100, blank=True, default="")
    location_landmark = models.CharField(max_length=150, blank=True, default="")
    location_city = models.CharField(max_length=80, blank=True, default="")
    location_state = models.CharField(max_length=2, blank=True, default="")
    location_text = models.CharField(
        max_length=200, blank=True, default="", help_text="Display text for the place"
    )
    location_comment = models.CharField(max_length=500, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    acknowledged_at = models.DateTimeField(
        null=True, blank=True, help_text="Reporter confirmed it's accurate and complete"
    )

    alert = models.ForeignKey(
        "alerts.Alert",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="spotter_reports",
        help_text="Alert the report was filed from (FR-45 link), if any",
    )

    # Filed from the report link on a TEST alert post (Config → Slack Streams → Test
    # messages): stored and shown like any report, but labelled TEST everywhere and posted
    # to Slack as a test.
    is_test = models.BooleanField(default=False)
    test_of = models.CharField(
        max_length=200, blank=True, default="", help_text="The test alert it was filed from"
    )

    moderation_status = models.CharField(max_length=10, choices=Moderation.choices)
    moderated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    moderated_at = models.DateTimeField(null=True, blank=True)
    # Net control rejected it (owner decision 2026-12-02): hidden from the map, the lists
    # and its Slack post; kept for the record and visible to net control.
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    rejected_reason = models.CharField(max_length=300, blank=True, default="")
    # FR-56: photos attached (uploads and / or links, in ReportPhoto), or one of the
    # no-photo answers; blank = the sender didn't say.
    photo_status = models.CharField(max_length=10, blank=True, default="")

    class Meta:
        db_table = "reports_spotter_report"
        constraints = [
            models.CheckConstraint(
                condition=Q(photo_status__in=["", "attached", "slack", "on_request", "none"]),
                name="reports_spotter_report_photo_status",
            ),
            models.CheckConstraint(
                condition=Q(location_source__in=["", "device", "map_tap", "geocoded"]),
                name="reports_spotter_report_location_source",
            ),
            models.CheckConstraint(
                condition=Q(source__in=list(SOURCES)),
                name="reports_spotter_report_source",
            ),
            models.CheckConstraint(
                condition=~Q(source="ham") | ~Q(source_callsign=""),
                name="reports_spotter_report_ham_source_callsign",
            ),
            models.CheckConstraint(
                condition=~Q(source__in=["public", "spotter"]) | ~Q(source_name=""),
                name="reports_spotter_report_3rd_party_name",
            ),
            models.CheckConstraint(
                condition=~Q(source="social") | ~Q(source_url=""),
                name="reports_spotter_report_social_url",
            ),
            models.CheckConstraint(
                condition=Q(source_phone="") | Q(source_phone__regex=r"^\+[1-9][0-9]{6,14}$"),
                name="reports_spotter_report_source_phone_e164",
            ),
            models.CheckConstraint(
                condition=Q(category__in=list(CATEGORIES)),
                name="reports_spotter_report_category",
            ),
            models.CheckConstraint(
                condition=Q(location_mode__in=list(LOCATION_MODES)),
                name="reports_spotter_report_location_mode",
            ),
            # A device/map report always has its point; a text one has its text.
            models.CheckConstraint(
                condition=Q(location_mode__in=["device", "map_tap"], location__isnull=False)
                | Q(location_mode="cross_streets")
                & ~Q(location_street1="")
                & ~Q(location_street2="")
                & ~Q(location_city="")
                & ~Q(location_state="")
                | Q(location_mode="landmark")
                & ~Q(location_landmark="")
                & ~Q(location_city="")
                & ~Q(location_state=""),
                name="reports_spotter_report_location_given",
            ),
            models.CheckConstraint(
                condition=Q(
                    geocode_status__in=["not_needed", "pending", "found", "not_found", "off"]
                ),
                name="reports_spotter_report_geocode_status",
            ),
            models.CheckConstraint(
                condition=Q(moderation_status__in=["published", "pending", "approved", "rejected"]),
                name="reports_spotter_report_moderation",
            ),
            # Registered submitters publish directly; anonymous ones go through moderation.
            models.CheckConstraint(
                condition=Q(
                    submitted_by__isnull=True,
                    moderation_status__in=["pending", "approved", "rejected"],
                )
                | Q(submitted_by__isnull=False, moderation_status="published"),
                name="reports_spotter_report_moderation_by_submitter",
            ),
            models.CheckConstraint(
                condition=Q(moderation_status__in=["published", "pending"])
                | Q(moderated_by__isnull=False, moderated_at__isnull=False),
                name="reports_spotter_report_moderation_recorded",
            ),
            models.CheckConstraint(
                condition=Q(is_test=True) | Q(test_of=""),
                name="reports_spotter_report_test_of_only_for_tests",
            ),
            models.CheckConstraint(
                condition=Q(magnitude__isnull=True) | Q(magnitude__gte=0),
                name="reports_spotter_report_magnitude_nonneg",
            ),
        ]
        indexes = [
            models.Index(fields=["-observed_at"], name="reports_report_observed_idx"),
            models.Index(
                fields=["created_at"],
                condition=Q(moderation_status="pending"),
                name="reports_report_pending_idx",
            ),
            GistIndex(fields=["location"], name="reports_report_location_gist"),
        ]


class Observation(models.Model):
    """One thing a report says was seen (a report can have several, all in its category).
    Field use per kind is in observations.py (e.g. hail: value inches, method chart/measured,
    detail = hail chart object)."""

    report = models.ForeignKey(
        SpotterReport, on_delete=models.CASCADE, related_name="observations", db_index=False
    )
    kind = models.CharField(max_length=20)
    value = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    value2 = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    method = models.CharField(max_length=10, blank=True, default="")
    beaufort = models.PositiveSmallIntegerField(null=True, blank=True)
    detail = models.CharField(max_length=30, blank=True, default="")
    qualifier = models.CharField(max_length=15, blank=True, default="")
    description = models.TextField(blank=True, default="")

    class Meta:
        db_table = "reports_observation"
        constraints = [
            models.UniqueConstraint(
                fields=["report", "kind"], name="reports_observation_one_per_kind"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=list(KINDS)), name="reports_observation_kind"
            ),
            models.CheckConstraint(
                condition=Q(method__in=["", "chart", "measured", "estimated"]),
                name="reports_observation_method",
            ),
            models.CheckConstraint(
                condition=Q(beaufort__isnull=True) | Q(beaufort__lte=12),
                name="reports_observation_beaufort",
            ),
            models.CheckConstraint(
                condition=~Q(kind__in=[k for k, (_, _, needs) in KINDS.items() if needs])
                | ~Q(description=""),
                name="reports_observation_description_required",
            ),
        ]

    def __str__(self):
        from .observations import describe

        return describe(self)


class CasualtyReport(models.Model):
    """Injuries / fatalities a report mentions. Kept apart from the report so it is never
    serialized by accident: not posted to Slack, not in the public feed or map. Readable by
    administrators only (a trusted group comes later)."""

    report = models.OneToOneField(
        SpotterReport, on_delete=models.CASCADE, related_name="casualties", primary_key=True
    )
    injuries = models.PositiveSmallIntegerField(default=0)
    fatalities = models.PositiveSmallIntegerField(default=0)
    notes = models.TextField(blank=True, default="")

    class Meta:
        db_table = "reports_casualty_report"

    def __str__(self):
        return f"{self.injuries} injured, {self.fatalities} killed"


class ReportEdit(models.Model):
    """A spotter's edit of their own report (FR-66): when, by whom and what changed.
    `changes` is [{"field": label, "before": text, "after": text, "public": bool}]; only
    public changes go to Slack (never sources' contacts or injuries / fatalities)."""

    id = models.BigAutoField(primary_key=True)
    report = models.ForeignKey(SpotterReport, on_delete=models.CASCADE, related_name="edits")
    edited_at = models.DateTimeField()
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    changes = models.JSONField(default=list)

    class Meta:
        db_table = "reports_report_edit"
        indexes = [models.Index(fields=["report", "-edited_at"], name="reports_edit_report_idx")]

    def __str__(self):
        return f"Edit of report {self.report_id} at {self.edited_at:%Y-%m-%d %H:%M}"


class ContentFlag(models.Model):
    """Someone reports a storm report as breaking the Code of Conduct (FR-106); a moderator
    hides it or dismisses the flag (FR-107). Hiding works like net control's Reject."""

    class Reason(models.TextChoices):
        FALSE = "false", "False or misleading report"
        MEDIA = "media", "Shows injured or deceased people, or other objectionable content"
        PRIVACY = "privacy", "Personal or casualty details that shouldn't be shared"
        ILLEGAL = "illegal", "Illegal content"
        HARASSMENT = "harassment", "Harassment or targeting someone"
        OTHER = "other", "Something else"

    class Outcome(models.TextChoices):
        OPEN = "", "Waiting for a moderator"
        HIDDEN = "hidden", "Report hidden"
        DISMISSED = "dismissed", "Dismissed"

    id = models.BigAutoField(primary_key=True)
    report = models.ForeignKey(SpotterReport, on_delete=models.CASCADE, related_name="flags")
    flagged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    flagged_at = models.DateTimeField()
    reason = models.CharField(max_length=12, choices=Reason.choices)
    note = models.CharField(max_length=500, blank=True, default="")
    outcome = models.CharField(max_length=9, choices=Outcome.choices, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decision_note = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        db_table = "reports_content_flag"
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    reason__in=["false", "media", "privacy", "illegal", "harassment", "other"]
                ),
                name="reports_content_flag_reason",
            ),
            models.CheckConstraint(
                condition=Q(outcome__in=["", "hidden", "dismissed"]),
                name="reports_content_flag_outcome",
            ),
            models.CheckConstraint(
                condition=Q(outcome="") | Q(decided_at__isnull=False),
                name="reports_content_flag_decided",
            ),
            # One open flag per person per report.
            models.UniqueConstraint(
                fields=["report", "flagged_by"],
                condition=Q(outcome=""),
                name="reports_content_flag_one_open",
            ),
        ]
        indexes = [models.Index(fields=["outcome", "-flagged_at"], name="reports_flag_queue_idx")]

    def __str__(self):
        return f"Flag on report {self.report_id}: {self.get_reason_display()}"


class ReportPhoto(models.Model):
    """A photo with a storm report (FR-56): an uploaded image, or a link the sender gave
    (with a stored copy when Config → Photos fetches links). Image files live in the photo
    storage the photo was saved to (`storage`: local disk or S3), so changing the setting
    later doesn't lose older photos. Files are re-encoded without their metadata; the
    photo's own time and GPS are kept here for net control (FR-97 privileged view)."""

    class Kind(models.TextChoices):
        UPLOAD = "upload", "Uploaded"
        LINK = "link", "Link"

    class Fetch(models.TextChoices):
        NONE = "", "Not fetched"
        PENDING = "pending", "Copy pending"
        COPIED = "copied", "Copied"
        FAILED = "failed", "Couldn't copy"

    id = models.BigAutoField(primary_key=True)
    report = models.ForeignKey(SpotterReport, on_delete=models.CASCADE, related_name="photos")
    kind = models.CharField(max_length=6, choices=Kind.choices)
    sort = models.PositiveSmallIntegerField(default=0)
    link_url = models.URLField(max_length=500, blank=True, default="")
    fetch_status = models.CharField(max_length=7, choices=Fetch.choices, blank=True, default="")
    fetch_error = models.CharField(max_length=200, blank=True, default="")
    storage = models.CharField(max_length=5, blank=True, default="", help_text="local or s3")
    file_name = models.CharField(max_length=255, blank=True, default="")
    thumb_name = models.CharField(max_length=255, blank=True, default="")
    original_name = models.CharField(max_length=255, blank=True, default="")
    original_type = models.CharField(max_length=50, blank=True, default="")
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    size_bytes = models.PositiveIntegerField(null=True, blank=True)
    taken_at = models.DateTimeField(null=True, blank=True, help_text="From the photo's metadata")
    taken_location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    client_key = models.CharField(
        max_length=80, blank=True, default="", help_text="The device's id for a retried upload"
    )
    added_at = models.DateTimeField()
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    hidden_reason = models.CharField(max_length=300, blank=True, default="")
    # Slack (Config → Photos: post photos): the bot's upload, reused on every redraw and
    # deleted when the photo is hidden or removed; webhook mode notes it was posted.
    slack_file_id = models.CharField(max_length=20, blank=True, default="")
    slack_posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "reports_report_photo"
        ordering = ["sort", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["upload", "link"]), name="reports_report_photo_kind"
            ),
            models.CheckConstraint(
                condition=Q(fetch_status__in=["", "pending", "copied", "failed"]),
                name="reports_report_photo_fetch_status",
            ),
            models.CheckConstraint(
                condition=Q(storage__in=["", "local", "s3"]),
                name="reports_report_photo_storage",
            ),
            # An upload has its file; a link has its URL.
            models.CheckConstraint(
                condition=Q(kind="upload") & ~Q(file_name="") & ~Q(storage="")
                | Q(kind="link") & ~Q(link_url=""),
                name="reports_report_photo_has_content",
            ),
            models.CheckConstraint(
                condition=Q(file_name="") | ~Q(storage=""),
                name="reports_report_photo_file_storage",
            ),
            models.UniqueConstraint(
                fields=["report", "client_key"],
                condition=~Q(client_key=""),
                name="reports_report_photo_client_key",
            ),
        ]
        indexes = [models.Index(fields=["report", "sort"], name="reports_photo_report_idx")]

    def __str__(self):
        return f"Photo {self.pk} of report {self.report_id}"

    @property
    def has_image(self):
        return bool(self.file_name)


class ShareLink(models.Model):
    """A link that shows one storm report, photos included, to someone who isn't signed in
    (FR-117). The URL carries `nonce` plus a signature made with the site's secret key, so
    the database alone can't produce working links. One live link per person per report;
    it expires after Config → Photos' share-link lifetime (none = never) and the sender,
    moderators and administrators can revoke it."""

    id = models.BigAutoField(primary_key=True)
    report = models.ForeignKey(SpotterReport, on_delete=models.CASCADE, related_name="share_links")
    nonce = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    last_used_at = models.DateTimeField(null=True, blank=True)
    uses = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "reports_share_link"
        constraints = [
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=models.F("created_at")),
                name="reports_share_link_expiry_after_creation",
            ),
        ]
        indexes = [models.Index(fields=["report", "created_by"], name="reports_share_report_idx")]

    def __str__(self):
        return f"Share link {self.pk} for report {self.report_id}"
