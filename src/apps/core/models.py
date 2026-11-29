from django.conf import settings
from django.db import models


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
        db_index=False,
    )
    modified_at = models.DateTimeField(auto_now=True)
    modified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        db_index=False,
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
        db_index=False,
    )

    class Meta:
        db_table = "core_site_setting"

    def __str__(self):
        return self.key
