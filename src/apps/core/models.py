from django.conf import settings
from django.db import models
from django.db.models import Q


class AuditModel(models.Model):
    """created/modified by/at on every table holding user-editable records (FR-65).

    *_by are nullable for rows written by the system (ingest jobs, seed data). Users are
    never hard-deleted (FR-119), so PROTECT keeps attribution intact.
    """

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    modified_at = models.DateTimeField(auto_now=True)
    modified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        abstract = True


class SiteSetting(models.Model):
    """Admin-panel overrides for configuration that can also come from the env file.

    Precedence (Goals: ".env file OR override with GUI, last modified wins"): a value here
    wins only if updated_at is newer than the env file's mtime. Secret values are stored
    encrypted by the application (is_secret marks which), never in plain text.
    """

    key = models.CharField(max_length=100, primary_key=True)
    value = models.JSONField()
    is_secret = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        db_table = "core_site_setting"

    def __str__(self):
        return self.key


class RetentionPolicy(AuditModel):
    """Per-table retention for the partitioned logs, editable in the admin panel.

    Lifecycle of each monthly partition:
      live table  --(archive_after_months)-->  <table>_archive  --(archive_keep_months)--> dropped
    Months are whole calendar months (UTC). A month is archived once it ended at least
    archive_after_months ago, and dropped from the archive once it ended at least
    archive_after_months + archive_keep_months ago. Defaults: 12 + 24.
    """

    class Table(models.TextChoices):
        LOGIN_EVENTS = "accounts_login_event", "Login events"
        SLACK_POSTS = "slack_post", "Slack relay log"

    table_name = models.CharField(max_length=63, choices=Table.choices, primary_key=True)
    is_enabled = models.BooleanField(default=True)
    archive_after_months = models.PositiveSmallIntegerField(
        default=12, help_text="Months a month's data stays in the live table before archiving."
    )
    archive_keep_months = models.PositiveSmallIntegerField(
        default=24, help_text="Months archived data is kept before it is dropped."
    )
    last_run_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_result = models.TextField(blank=True, default="", editable=False)
    last_error = models.TextField(blank=True, default="", editable=False)

    class Meta:
        db_table = "core_retention_policy"
        verbose_name_plural = "retention policies"
        constraints = [
            models.CheckConstraint(
                condition=Q(archive_after_months__gte=1),
                name="core_retention_policy_after_min",
            ),
            models.CheckConstraint(
                condition=Q(archive_keep_months__gte=1),
                name="core_retention_policy_keep_min",
            ),
            models.CheckConstraint(
                condition=Q(table_name__in=["accounts_login_event", "slack_post"]),
                name="core_retention_policy_table",
            ),
        ]

    def __str__(self):
        return self.get_table_name_display()
