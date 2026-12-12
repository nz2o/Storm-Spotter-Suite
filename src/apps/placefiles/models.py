"""Placefiles (GRLevelX format) drawn on the maps (FR-149, owner decisions 2026-12-07).

Site-wide ones (owner null) are added by administrators in Config → Polling → Placefiles, from a URL
the server fetches and refreshes or from an uploaded file, and are offered to everyone (and
optionally drawn on Slack alert maps). A user's own (owner set) are uploaded files only,
seen only by them, and never cause anything to be fetched from outside.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import AuditModel


class Placefile(AuditModel):
    class Kind(models.TextChoices):
        URL = "url", "Live URL"
        UPLOAD = "upload", "Uploaded file"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="placefiles",
    )
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=6, choices=Kind.choices)
    url = models.URLField(max_length=1000, blank=True, default="")
    # GR-style request parameters (?version=1.2&lat=…&lon=…, the primary CWA's centre).
    send_location = models.BooleanField(default=True)
    text = models.TextField(blank=True, default="")
    parsed = models.JSONField(default=dict, blank=True)
    # From the file's Refresh/RefreshSeconds unless an administrator set one.
    refresh_seconds = models.PositiveIntegerField(default=300)
    refresh_override = models.BooleanField(default=False)
    fetched_at = models.DateTimeField(null=True, blank=True)  # last good copy
    attempted_at = models.DateTimeField(null=True, blank=True)  # last try, good or not
    fetch_error = models.CharField(max_length=500, blank=True, default="")
    is_enabled = models.BooleanField(default=True)
    default_on = models.BooleanField(default=False)
    on_slack = models.BooleanField(default=False)
    sort = models.IntegerField(default=0)

    class Meta:
        db_table = "placefiles_placefile"
        ordering = ["sort", "name", "id"]
        indexes = [models.Index(fields=["owner", "sort"], name="placefiles_owner_sort")]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["url", "upload"]), name="placefiles_kind_valid"
            ),
            # Only administrators' (site-wide) placefiles may be fetched from a URL.
            models.CheckConstraint(
                condition=Q(kind="upload") | Q(owner__isnull=True, kind="url"),
                name="placefiles_url_site_only",
            ),
            models.CheckConstraint(
                condition=Q(owner__isnull=True) | Q(default_on=False, on_slack=False),
                name="placefiles_user_not_shared",
            ),
            models.CheckConstraint(
                condition=Q(refresh_seconds__gte=30), name="placefiles_refresh_min"
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def site_wide(self):
        return self.owner_id is None

    @property
    def item_count(self):
        return len((self.parsed or {}).get("items") or [])


class PlacefileAsset(models.Model):
    """An icon sheet or image a placefile refers to, re-encoded as PNG."""

    placefile = models.ForeignKey(Placefile, on_delete=models.CASCADE, related_name="assets")
    name = models.CharField(max_length=500)  # as the placefile refers to it
    data = models.BinaryField()
    content_type = models.CharField(max_length=40, default="image/png")
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    fetched_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "placefiles_asset"
        constraints = [
            models.UniqueConstraint(fields=["placefile", "name"], name="placefiles_asset_unique")
        ]


class FeedKey(models.Model):
    """A person's private link to the site's own data as GR placefiles (FR-79): storm reports,
    repeaters, net stations and net notes, each at its own URL with this key. Anyone with the
    link sees what that person may see, so it's shown only to them and can be replaced (the
    old links stop working at once)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="placefile_feed"
    )
    key = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "placefiles_feed_key"
        constraints = [
            models.CheckConstraint(
                condition=Q(key__regex=r"^[A-Za-z0-9_-]{32,64}$"), name="placefiles_feed_key_format"
            )
        ]

    def __str__(self):
        return f"Placefile link for {self.user}"
