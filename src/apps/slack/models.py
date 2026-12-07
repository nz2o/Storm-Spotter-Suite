"""Slack relay configuration and delivery log (FR-1, FR-32–35, FR-40–43, FR-133–135)."""

from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q

from apps.core.models import AuditModel


class DeliveryMethod(models.TextChoices):
    BOT = "bot", "Bot token (preferred)"
    WEBHOOK = "webhook", "Incoming webhooks (fallback)"


# SPC convective categories, lowest to highest.
SPC_CATEGORY_CHOICES = [
    ("TSTM", "General thunderstorms"),
    ("MRGL", "Marginal"),
    ("SLGT", "Slight"),
    ("ENH", "Enhanced"),
    ("MDT", "Moderate"),
    ("HIGH", "High"),
]


class SlackConfig(AuditModel):
    """Instance-wide Slack settings (single row, id = 1). FR-34, FR-134."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    delivery_method = models.CharField(
        max_length=7, choices=DeliveryMethod.choices, default=DeliveryMethod.BOT
    )
    # Ciphertext, encrypted by the application with FIELD_ENCRYPTION_KEY. Never plain text.
    bot_token_encrypted = models.TextField(blank=True, default="")
    team_id = models.CharField(max_length=20, blank=True, default="")
    team_name = models.CharField(max_length=100, blank=True, default="")
    bot_user_id = models.CharField(max_length=20, blank=True, default="")

    class Meta:
        db_table = "slack_config"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="slack_config_singleton"),
            models.CheckConstraint(
                condition=Q(delivery_method__in=["bot", "webhook"]),
                name="slack_config_delivery_method",
            ),
        ]


class RelayStream(AuditModel):
    """One of the three relay streams (FR-133), with its destination and filters (FR-35)."""

    class Code(models.TextChoices):
        ALERTS = "alerts", "NWS watches, warnings, advisories & outlooks"
        LSR = "lsr", "Local Storm Reports"
        SPOTTER = "spotter", "Unconfirmed spotter reports"
        SPC = "spc", "SPC outlooks & discussions"

    code = models.CharField(max_length=10, choices=Code.choices, unique=True)
    is_enabled = models.BooleanField(default=False)
    # Alerts whose latest version was sent at or before this are never auto-posted
    # (set when the stream is enabled, and after relay downtime).
    baseline_at = models.DateTimeField(null=True, blank=True)
    channel_id = models.CharField(max_length=20, blank=True, default="", help_text="Bot mode")
    webhook_url_encrypted = models.TextField(blank=True, default="", help_text="Webhook mode")
    # FR-35 axis 1: which NWS text product types this stream carries (e.g. HWO on "alerts").
    product_types = ArrayField(models.CharField(max_length=3), default=list, blank=True)
    # SPC stream: lowest Day 1–3 categorical risk over the CWAs that gets posted.
    spc_min_category = models.CharField(max_length=4, choices=SPC_CATEGORY_CHOICES, default="TSTM")
    # FR-45: alert posts carry a "Report what you see" link to the report form.
    include_report_link = models.BooleanField(default=True)
    # FR-151: CWA streams can send each CWA's posts to its own channel/webhook
    # (RelayStreamOffice); a CWA without one uses this stream's channel/webhook.
    split_by_cwa = models.BooleanField(default=False)

    # FR-35 axis 2: which alert event types (alerts stream). Empty = all.
    event_types = models.ManyToManyField(
        "alerts.EventType", through="RelayStreamEventType", related_name="+", blank=True
    )

    class Meta:
        db_table = "slack_relay_stream"
        constraints = [
            models.CheckConstraint(
                condition=Q(code__in=["alerts", "lsr", "spotter", "spc"]),
                name="slack_relay_stream_code",
            ),
            models.CheckConstraint(
                condition=Q(spc_min_category__in=[c for c, _ in SPC_CATEGORY_CHOICES]),
                name="slack_relay_stream_spc_min_category",
            ),
        ]

    def __str__(self):
        return self.code


class RelayStreamEventType(models.Model):
    stream = models.ForeignKey(RelayStream, on_delete=models.CASCADE)
    event_type = models.ForeignKey("alerts.EventType", on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "slack_relay_stream_event_type"
        constraints = [
            models.UniqueConstraint(
                fields=["stream", "event_type"], name="slack_relay_stream_event_type_uniq"
            ),
        ]


class RelayStreamOffice(AuditModel):
    """FR-151: a CWA stream's destination for one CWA (used while the stream is split by
    CWA). Blank fields fall back to the stream's own channel / webhook."""

    stream = models.ForeignKey(RelayStream, on_delete=models.CASCADE, related_name="offices")
    office = models.ForeignKey("alerts.Office", on_delete=models.CASCADE, related_name="+")
    channel_id = models.CharField(max_length=20, blank=True, default="", help_text="Bot mode")
    webhook_url_encrypted = models.TextField(blank=True, default="", help_text="Webhook mode")

    class Meta:
        db_table = "slack_relay_stream_office"
        constraints = [
            models.UniqueConstraint(
                fields=["stream", "office"], name="slack_relay_stream_office_uniq"
            ),
        ]


class SlackThread(models.Model):
    """A Slack post of an alert in a stream (bot mode, FR-135).

    An alert can have several: the first post plus any manual re-posts ("Re-post as new",
    FR-110). Later UPDATED/CANCELLED/EXPIRED actions edit every copy (chat.update) so none
    shows stale content, and reply only in the thread of the most recent copy.
    """

    stream = models.ForeignKey(RelayStream, on_delete=models.PROTECT, related_name="+")
    alert = models.ForeignKey(
        "alerts.Alert", on_delete=models.PROTECT, related_name="slack_threads"
    )
    channel_id = models.CharField(max_length=20)
    ts = models.CharField(max_length=20, help_text="Slack message timestamp/id")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "slack_thread"
        constraints = [
            models.UniqueConstraint(fields=["channel_id", "ts"], name="slack_thread_message_uniq"),
        ]
        indexes = [
            models.Index(
                fields=["stream", "alert", "-created_at"], name="slack_thread_alert_recent_idx"
            ),
        ]


class SlackPost(models.Model):
    """Append-only log of every relay attempt (FR-39–42; feeds FR-74). Partitioned monthly
    on posted_at. Exactly one of alert / storm report / spotter report / text product /
    SPC product is the subject.

    The real table is created by hand-written DDL in the migration (PARTITION BY RANGE,
    PRIMARY KEY (id, posted_at)); Django treats `id` as the primary key for lookups.
    """

    class Action(models.TextChoices):
        NEW = "new"
        UPDATED = "updated"
        CANCELLED = "cancelled"
        EXPIRED = "expired"
        MANUAL = "manual", "Manual (re)transmission"
        TEST = "test", "Test message"

    id = models.BigAutoField(primary_key=True)
    posted_at = models.DateTimeField()
    stream = models.ForeignKey(RelayStream, on_delete=models.PROTECT, related_name="+")
    delivery_method = models.CharField(max_length=7, choices=DeliveryMethod.choices)
    action = models.CharField(max_length=10, choices=Action.choices)

    alert = models.ForeignKey(
        "alerts.Alert", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    alert_version = models.ForeignKey(
        "alerts.AlertVersion", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    storm_report = models.ForeignKey(
        "alerts.LocalStormReport", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    spotter_report = models.ForeignKey(
        "reports.SpotterReport", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    text_product = models.ForeignKey(
        "alerts.TextProduct", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    spc_product = models.ForeignKey(
        "alerts.SpcProduct", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    channel_id = models.CharField(max_length=20, blank=True, default="")
    ts = models.CharField(max_length=20, blank=True, default="")
    thread_ts = models.CharField(max_length=20, blank=True, default="")
    succeeded = models.BooleanField()
    error = models.TextField(blank=True, default="")
    # When NWS issued the relayed product, for issuance-to-post latency (FR-74).
    source_issued_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "slack_post"
        # Partitioned: DDL is hand-written in this app's migrations, not generated.
        managed = False
