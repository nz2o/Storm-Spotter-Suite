"""NWS data: offices/CWAs, alert event types, alerts and their versions, text products, LSRs.

Geometry is stored as geometry(..., 4326) (lon/lat, WGS 84) with GiST indexes; distance
calculations cast to geography where accuracy matters (e.g. FR-87 nautical miles).
"""

from django.contrib.gis.db import models as gis
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GistIndex
from django.db import models
from django.db.models import Q


class Office(models.Model):
    """An NWS Weather Forecast Office / County Warning Area (FR-36)."""

    code = models.CharField(max_length=4, primary_key=True, help_text='e.g. "BMX"')
    name = models.CharField(max_length=100)
    state = models.CharField(max_length=2, blank=True, default="")
    timezone = models.CharField(max_length=40, blank=True, default="")
    boundary = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)
    is_selected = models.BooleanField(default=False, help_text="Poll and relay this CWA.")
    is_primary = models.BooleanField(default=False, help_text="Exactly one selected CWA.")

    class Meta:
        db_table = "alerts_office"
        constraints = [
            models.UniqueConstraint(
                fields=["is_primary"],
                condition=Q(is_primary=True),
                name="alerts_office_one_primary",
            ),
            models.CheckConstraint(
                condition=Q(is_primary=False) | Q(is_selected=True),
                name="alerts_office_primary_is_selected",
            ),
        ]
        indexes = [GistIndex(fields=["boundary"], name="alerts_office_boundary_gist")]

    def __str__(self):
        return self.code


class EventType(models.Model):
    """NWS alert event type, e.g. "Tornado Warning" (FR-35 filter axis, FR-112 emoji).

    New types seen in the feed are inserted automatically, so filters can reference them.
    """

    name = models.CharField(max_length=100, unique=True)
    phenomenon = models.CharField(max_length=2, blank=True, default="", help_text="VTEC, e.g. TO")
    significance = models.CharField(
        max_length=1, blank=True, default="", help_text="VTEC: W, A, Y, S, ..."
    )
    emoji = models.CharField(max_length=32, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "alerts_event_type"

    def __str__(self):
        return self.name


class Alert(models.Model):
    """One NWS alert lineage, e.g. one VTEC event (FR-38). Versions hang off it.

    event_key: "O.NEW"-independent VTEC key "KBMX.TO.W.0042.2026" when the alert has VTEC,
    otherwise the CAP identifier of the first message. Current state (status, geometry,
    times) is denormalized here from the latest version so map/relay queries never scan
    the partitioned version table.
    """

    class Status(models.TextChoices):
        ACTIVE = "active"
        CANCELLED = "cancelled"
        EXPIRED = "expired"

    event_key = models.CharField(max_length=120, unique=True)
    office = models.ForeignKey(Office, on_delete=models.PROTECT, null=True, related_name="alerts")
    event_type = models.ForeignKey(EventType, on_delete=models.PROTECT, related_name="alerts")
    vtec_phenomenon = models.CharField(max_length=2, blank=True, default="")
    vtec_significance = models.CharField(max_length=1, blank=True, default="")
    vtec_etn = models.PositiveIntegerField(null=True, blank=True)
    vtec_year = models.PositiveSmallIntegerField(null=True, blank=True)

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    headline = models.TextField(blank=True, default="")
    area_desc = models.TextField(blank=True, default="")
    geom = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)
    first_sent_at = models.DateTimeField()
    last_sent_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    # Latest version: (id, sent_at) of alerts_alert_version. No FK constraint, because that
    # table is partitioned and its key is (id, sent_at); see the schema review doc.
    latest_version_id = models.BigIntegerField(null=True, blank=True)

    class Meta:
        db_table = "alerts_alert"
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["active", "cancelled", "expired"]),
                name="alerts_alert_status",
            ),
        ]
        indexes = [
            models.Index(
                fields=["expires_at"],
                condition=Q(status="active"),
                name="alerts_alert_active_expiry_idx",
            ),
            models.Index(fields=["office", "-last_sent_at"], name="alerts_alert_office_sent_idx"),
            GistIndex(fields=["geom"], name="alerts_alert_geom_gist"),
        ]


class AlertVersion(models.Model):
    """Every CAP message received for an alert (FR-38/39). Partitioned monthly on sent_at.

    The real table is created by hand-written DDL in the migration (PARTITION BY RANGE,
    PRIMARY KEY (id, sent_at)); Django treats `id` as the primary key for lookups.
    """

    class MessageType(models.TextChoices):
        ALERT = "Alert"
        UPDATE = "Update"
        CANCEL = "Cancel"

    id = models.BigAutoField(primary_key=True)
    sent_at = models.DateTimeField()
    alert = models.ForeignKey(Alert, on_delete=models.PROTECT, related_name="versions")
    cap_id = models.CharField(max_length=200, help_text="api.weather.gov alert id (URN)")
    message_type = models.CharField(max_length=6, choices=MessageType.choices)
    effective_at = models.DateTimeField(null=True, blank=True)
    onset_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    severity = models.CharField(max_length=10, blank=True, default="")
    certainty = models.CharField(max_length=10, blank=True, default="")
    urgency = models.CharField(max_length=10, blank=True, default="")
    headline = models.TextField(blank=True, default="")
    description = models.TextField(blank=True, default="")
    instruction = models.TextField(blank=True, default="")
    area_desc = models.TextField(blank=True, default="")
    geom = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)
    affected_zones = ArrayField(
        models.CharField(max_length=6), default=list, blank=True, help_text="UGC zone codes"
    )
    vtec = ArrayField(
        models.CharField(max_length=60), default=list, blank=True, help_text="Raw P-VTEC strings"
    )
    references = models.JSONField(default=list, help_text="CAP references (prior messages)")
    content_sha256 = models.CharField(
        max_length=64, help_text="Hash of relay-relevant fields; unchanged hash = no repost"
    )
    raw = models.JSONField(help_text="Full CAP/GeoJSON feature as received")
    received_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_alert_version"
        # Partitioned: DDL is hand-written in this app's migrations, not generated.
        managed = False


class TextProduct(models.Model):
    """An NWS text product fetched from /products (LSR, HWO; FR-37, FR-121)."""

    product_id = models.CharField(max_length=100, unique=True, help_text="api.weather.gov id")
    product_type = models.CharField(max_length=3, help_text='"LSR", "HWO", ...')
    office = models.ForeignKey(Office, on_delete=models.PROTECT, related_name="text_products")
    issued_at = models.DateTimeField()
    product_text = models.TextField()
    received_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_text_product"
        indexes = [
            models.Index(
                fields=["office", "product_type", "-issued_at"],
                name="alerts_text_product_lookup_idx",
            ),
        ]


class LocalStormReport(models.Model):
    """One report parsed out of an LSR text product (FR-37).

    The same report can reappear in later (summary/corrected) LSR products, so rows are
    deduplicated on dedupe_key (hash of office, event time, type, location), not on product.
    """

    text_product = models.ForeignKey(
        TextProduct, on_delete=models.PROTECT, related_name="storm_reports"
    )
    office = models.ForeignKey(Office, on_delete=models.PROTECT, related_name="+", db_index=False)
    event_at = models.DateTimeField()
    event_type = models.CharField(max_length=40, help_text='LSR wording, e.g. "HAIL"')
    magnitude = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    magnitude_units = models.CharField(max_length=10, blank=True, default="")
    magnitude_qualifier = models.CharField(
        max_length=1, blank=True, default="", help_text="E estimated, M measured, U unknown"
    )
    location = models.CharField(max_length=100, help_text="LSR place text, e.g. 2 N Pelham")
    county = models.CharField(max_length=60, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")
    source = models.CharField(max_length=60, blank=True, default="")
    remarks = models.TextField(blank=True, default="")
    geom = gis.PointField(srid=4326, spatial_index=False)
    dedupe_key = models.CharField(max_length=64, unique=True)
    received_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_local_storm_report"
        indexes = [
            models.Index(fields=["office", "-event_at"], name="alerts_lsr_office_event_idx"),
            GistIndex(fields=["geom"], name="alerts_lsr_geom_gist"),
        ]
