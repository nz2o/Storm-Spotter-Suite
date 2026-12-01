"""Spotter storm reports (FR-3, FR-46/47, FR-131/132)."""

import uuid

from django.conf import settings
from django.contrib.gis.db import models as gis
from django.contrib.postgres.indexes import GistIndex
from django.db import models
from django.db.models import Q

from apps.core.models import AuditModel

# Pin colours by hazard code: Slack report maps (FR-4) and the live map (FR-8).
HAZARD_PIN_COLORS = {
    "hail": "#00C000",
    "wind_damage": "#1E90FF",
    "flooding": "#00A0A0",
    "tornado_funnel": "#FF0000",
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

    hazard = models.ForeignKey(HazardType, on_delete=models.PROTECT, related_name="+")
    magnitude = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    observed_at = models.DateTimeField()
    location = gis.PointField(srid=4326, spatial_index=False)
    location_source = models.CharField(max_length=10, choices=LocationSource.choices)
    location_accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    location_text = models.CharField(max_length=200, blank=True, default="")
    notes = models.TextField(blank=True, default="")

    alert = models.ForeignKey(
        "alerts.Alert",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="spotter_reports",
        help_text="Alert the report was filed from (FR-45 link), if any",
    )

    # Filed from the report link on a TEST alert post (Config → Test messages): stored and
    # shown like any report, but labelled TEST everywhere and posted to Slack as a test.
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

    class Meta:
        db_table = "reports_spotter_report"
        constraints = [
            models.CheckConstraint(
                condition=Q(location_source__in=["device", "map_tap", "geocoded"]),
                name="reports_spotter_report_location_source",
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
