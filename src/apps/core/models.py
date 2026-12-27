from django.conf import settings
from django.contrib.gis.db import models as gis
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
    """Settings kept in the database: the Config pages' own settings, and ("conf.<NAME>")
    the ones that replace env variables (apps.core.conf, Config → Site settings).

    For a "conf." row, last modified wins against the env file: it counts only if it's
    newer than when the env value was first seen (EnvSeen). Secret values are stored
    encrypted by the application (is_secret marks which), never in plain text. Every change,
    from the app or from SQL, is recorded in core_site_setting_history by a trigger.
    """

    key = models.CharField(max_length=100, primary_key=True)
    value = models.JSONField()
    is_secret = models.BooleanField(default=False)
    description = models.TextField(
        blank=True, default="", help_text="What the setting is (for whoever reads the table)"
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    MEMO = "site_setting"

    class Meta:
        db_table = "core_site_setting"

    def __str__(self):
        return self.key

    @classmethod
    def read(cls, key):
        """The row for key, or None: what filter(key=key).first() returns, but asked once
        per web request (apps.core.request_memo; any save or delete forgets). Each caller
        gets its own copy, so changing one in place never shows up in another's."""
        import copy

        from . import request_memo

        row = request_memo.get(cls.MEMO, key, lambda: cls.objects.filter(key=key).first())
        return copy.deepcopy(row)


class EnvSeen(models.Model):
    """When each env value behind a Config → Site setting was first seen (apps.core.conf):
    the env file's side of "last modified wins". The fingerprint is keyed with the secret
    key, so it says nothing about a secret's value."""

    name = models.CharField(max_length=100, primary_key=True, help_text="Env variable")
    fingerprint = models.CharField(max_length=64)
    first_seen_at = models.DateTimeField()

    class Meta:
        db_table = "core_env_seen"


class SiteSettingHistory(models.Model):
    """Every change to core_site_setting, written by a database trigger (migration
    core.0007), so changes made with SQL are recorded too. Secret values are masked."""

    class Action(models.TextChoices):
        INSERT = "insert"
        UPDATE = "update"
        DELETE = "delete"

    id = models.BigAutoField(primary_key=True)
    key = models.CharField(max_length=100)
    action = models.CharField(max_length=6, choices=Action.choices)
    old_value = models.JSONField(null=True, blank=True)
    new_value = models.JSONField(null=True, blank=True)
    changed_at = models.DateTimeField()
    db_user = models.CharField(max_length=63, help_text="The database login that made it")
    app_user_id = models.BigIntegerField(
        null=True, blank=True, help_text="The app account, when made through the app"
    )

    class Meta:
        db_table = "core_site_setting_history"
        ordering = ["-changed_at", "-id"]
        indexes = [models.Index(fields=["key", "-changed_at"], name="core_setting_history_key")]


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


def normalize_place(text):
    """The key a typed place is remembered under: lower case, punctuation and extra spaces
    dropped ("123 Main St., Pelham AL" -> "123 main st pelham al")."""
    import re

    return " ".join(re.sub(r"[^\w\s#&/-]", " ", (text or "").lower()).split())[:200]


class Place(models.Model):
    """A place someone typed, with where it is (owner decision 2026-12-02): looked up once
    with a geocoder, or pinned on a map by net control, then reused without asking a
    geocoder again. A pinned spot replaces a geocoder's guess for the same text."""

    class Source(models.TextChoices):
        GEOCODER = "geocoder", "Geocoder"
        PINNED = "pinned", "Pinned on a map"

    key = models.CharField(max_length=200, unique=True, help_text="Normalized text")
    text = models.CharField(max_length=200, help_text="As first typed")
    location = gis.PointField(srid=4326, spatial_index=False)
    source = models.CharField(max_length=10, choices=Source.choices)
    provider = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    uses = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "core_place"
        constraints = [
            models.CheckConstraint(
                condition=Q(source__in=["geocoder", "pinned"]), name="core_place_source"
            ),
        ]

    def __str__(self):
        return self.text


class ZipCentroid(models.Model):
    """US ZIP code centres (Census ZCTA internal points), for placing someone on the map
    from their profile's ZIP when the device can't (FR-86). Loaded with
    `manage.py load_zip_centroids` or from Config → Reports; replaced whole on each load."""

    zip_code = models.CharField(max_length=5, primary_key=True)
    location = gis.PointField(srid=4326, spatial_index=False)

    class Meta:
        db_table = "core_zip_centroid"
        constraints = [
            models.CheckConstraint(
                condition=Q(zip_code__regex=r"^[0-9]{5}$"), name="core_zip_centroid_format"
            ),
        ]

    def __str__(self):
        return self.zip_code


class RateLimitHit(models.Model):
    """How often a rate limit was hit, counted per hour: an outside API answering us with
    HTTP 429 ("upstream"), or this site turning a person away for going over one of its own
    limits ("site"). A row exists only for hours with a hit; kept about a year. Shown on
    Config → Status."""

    class Side(models.TextChoices):
        UPSTREAM = "upstream", "An outside API limited us"
        SITE = "site", "This site limited a person"

    hour = models.DateTimeField()
    side = models.CharField(max_length=8, choices=Side.choices)
    name = models.CharField(max_length=120)  # API host, or this site's limit key
    hits = models.PositiveIntegerField(default=1)
    last_at = models.DateTimeField()
    last_detail = models.CharField(max_length=200, blank=True)

    class Meta:
        db_table = "core_rate_limit_hit"
        constraints = [
            models.UniqueConstraint(
                fields=["hour", "side", "name"], name="core_rate_limit_hit_hour_side_name"
            ),
            models.CheckConstraint(
                condition=Q(side__in=["upstream", "site"]), name="core_rate_limit_hit_side"
            ),
        ]

    def __str__(self):
        return f"{self.side} {self.name} {self.hour:%Y-%m-%d %H}:00 ×{self.hits}"
