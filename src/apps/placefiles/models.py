"""Placefiles (GRLevelX format) drawn on the maps (FR-149, owner decisions 2026-12-07).

Site-wide ones (owner null) are added by administrators in Config → Polling → Placefiles, from a URL
the server fetches and refreshes or from an uploaded file, and are offered to everyone (and
optionally drawn on Slack alert maps). A user's own (owner set) are uploaded files only,
seen only by them, and never cause anything to be fetched from outside.
"""

from django.conf import settings
from django.contrib.gis.db import models as gis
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


# --- Place lists (FR-90, FR-91, FR-181, FR-182; owner request 2026-12-16) -------------------
# A person's own lists of named places (points or areas) drawn on their map, each item with an
# emoji or a small icon. A list is private to its owner; they can ask the administrators to
# make it public, and once approved the administrators own it (shown to everyone who turns it
# on in Layers; the person is credited as submitter).


class PlaceIcon(models.Model):
    """A small PNG for list items (re-encoded, at most 64 × 64). Owned by whoever uploaded it
    and seen only by them until a list using it is approved, or an administrator adds it to
    the site library (owner null): then it's public, offered to everyone."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="place_icons",
        db_index=False,  # placefiles_icon_owner (partial) covers it
    )
    is_public = models.BooleanField(default=False)
    name = models.CharField(max_length=100, blank=True, default="")
    data = models.BinaryField()
    width = models.PositiveSmallIntegerField(default=0)
    height = models.PositiveSmallIntegerField(default=0)
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "placefiles_place_icon"
        ordering = ["name", "id"]
        indexes = [
            models.Index(
                fields=["owner"], name="placefiles_icon_owner", condition=Q(owner__isnull=False)
            ),
            models.Index(
                fields=["name"], name="placefiles_icon_public", condition=Q(is_public=True)
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(owner__isnull=False) | Q(is_public=True),
                name="placefiles_icon_site_public",
            ),
            models.CheckConstraint(
                condition=Q(width__lte=64) & Q(height__lte=64), name="placefiles_icon_size"
            ),
        ]

    def __str__(self):
        return self.name or f"Icon {self.pk}"


class PlaceList(AuditModel):
    class Status(models.TextChoices):
        PRIVATE = "private", "Private"
        REQUESTED = "requested", "Waiting for review"
        PUBLIC = "public", "Public"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="place_lists",
        db_index=False,  # placefiles_list_owner (partial) covers it
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    name = models.CharField(max_length=100)
    color = models.CharField(max_length=7, default="#7cc4fa")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PRIVATE)
    request_note = models.CharField(max_length=500, blank=True, default="")
    requested_at = models.DateTimeField(null=True, blank=True)
    # An administrator's note on a declined request, shown to the owner until they ask again.
    review_note = models.CharField(max_length=500, blank=True, default="")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    is_enabled = models.BooleanField(default=True)
    default_on = models.BooleanField(default=False)
    sort = models.IntegerField(default=0)
    # Alert lists (owner request 2026-12-19): this list's places inside an NWS alert are
    # listed with it. A public list: an administrator's choice (also in Slack); a private
    # one: its owner's (in the app, for them only).
    in_alerts = models.BooleanField(default=False)

    class Meta:
        db_table = "placefiles_place_list"
        ordering = ["sort", "name", "id"]
        indexes = [
            models.Index(
                fields=["owner"], name="placefiles_list_owner", condition=Q(owner__isnull=False)
            ),
            models.Index(
                fields=["sort", "name"],
                name="placefiles_list_public",
                condition=Q(status="public"),
            ),
            models.Index(
                fields=["requested_at"],
                name="placefiles_list_requested",
                condition=Q(status="requested"),
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["private", "requested", "public"]),
                name="placefiles_list_status_valid",
            ),
            # Public lists belong to the site (administrators); the others to their owner.
            models.CheckConstraint(
                condition=Q(status="public", owner__isnull=True)
                | (~Q(status="public") & Q(owner__isnull=False)),
                name="placefiles_list_owner_status",
            ),
            models.CheckConstraint(
                condition=Q(status="public") | Q(default_on=False),
                name="placefiles_list_default_public",
            ),
            models.CheckConstraint(
                condition=Q(color__regex=r"^#[0-9a-f]{6}$"), name="placefiles_list_color"
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_public(self):
        return self.status == self.Status.PUBLIC


class PlaceItem(models.Model):
    """One named place in a list: a point or an area (polygon), with comments and an emoji
    or icon (not both; neither draws a dot in the list's colour)."""

    list = models.ForeignKey(
        PlaceList,
        on_delete=models.CASCADE,
        related_name="items",
        db_index=False,  # placefiles_item_list_sort leads with it
    )
    name = models.CharField(max_length=100)
    comments = models.TextField(max_length=2000, blank=True, default="")
    geom = gis.GeometryField(srid=4326, spatial_index=False)
    emoji = models.CharField(max_length=16, blank=True, default="")
    icon = models.ForeignKey(
        PlaceIcon, on_delete=models.PROTECT, null=True, blank=True, related_name="items"
    )
    sort = models.IntegerField(default=0)
    modified_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "placefiles_place_item"
        ordering = ["sort", "name", "id"]
        indexes = [models.Index(fields=["list", "sort"], name="placefiles_item_list_sort")]
        constraints = [
            models.CheckConstraint(
                condition=Q(emoji="") | Q(icon__isnull=True), name="placefiles_item_one_marker"
            ),
        ]

    def __str__(self):
        return self.name
