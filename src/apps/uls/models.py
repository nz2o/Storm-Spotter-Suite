"""FCC ULS amateur licenses (FR-24), their map locations (FR-25), the address fixes
administrators make, and the record of each refresh (FR-26).

All of it is public FCC data (owner decision 2026-12-17): no part is private, so there's no
masking or separation. Keys are MD5 hashes of the address, held in uuid columns: 16 bytes,
fixed length, small indexes. They're for speed, not secrecy.

- raw_key: the address exactly as filed (street, PO box, city, state, ZIP5), upper-cased and
  trimmed. Overrides hang off it, so a fix comes back each refresh while the FCC record
  stays the same, and covers everyone filed at that address.
- norm_key: the address after USPS-style normalization (apps.uls.normalize). The geocode
  cache hangs off it, so "123 North Main Street" and "123 N Main St" share one lookup.
"""

from django.conf import settings
from django.contrib.gis.db import models as gis
from django.db import models
from django.db.models import Q
from django.db.models.functions import Substr


class Precision(models.TextChoices):
    PENDING = "", "Not located yet"
    ADDRESS = "address", "Street address"
    PINNED = "pinned", "Pinned by an administrator"
    ZIP = "zip", "Approximate (ZIP code centre)"
    NONE = "none", "Not found"
    HIDDEN = "hidden", "Left off the map"


class Service(models.TextChoices):
    AMATEUR = "amateur", "Amateur"
    GMRS = "gmrs", "GMRS"


class License(models.Model):
    """One active license (HD status A): amateur (radio service HA or HV) or GMRS (ZA), with
    its licensee's name and mailing address (EN, entity type L) and, for amateur, operator
    class (AM). Rows are replaced from each full file and each daily change file of their
    service; licenses that leave the file are deleted."""

    usi = models.BigIntegerField(primary_key=True, help_text="FCC unique system identifier")
    service = models.CharField(max_length=8, choices=Service.choices, default=Service.AMATEUR)
    callsign = models.CharField(max_length=10)  # indexed in Meta
    name = models.CharField(max_length=200, blank=True, default="")
    first_name = models.CharField(max_length=40, blank=True, default="")
    last_name = models.CharField(max_length=60, blank=True, default="")
    applicant_type = models.CharField(
        max_length=1, blank=True, default="", help_text="I individual, B club, ..."
    )
    operator_class = models.CharField(max_length=1, blank=True, default="")
    trustee_callsign = models.CharField(max_length=10, blank=True, default="")
    previous_callsign = models.CharField(max_length=10, blank=True, default="")
    street = models.CharField(max_length=120, blank=True, default="")
    po_box = models.CharField(max_length=40, blank=True, default="")
    city = models.CharField(max_length=60, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")  # indexed in Meta
    zip_code = models.CharField(max_length=10, blank=True, default="")
    granted = models.DateField(null=True, blank=True)
    expires = models.DateField(null=True, blank=True)
    last_action = models.DateField(null=True, blank=True)
    raw_key = models.UUIDField(db_index=True)
    norm_key = models.UUIDField(null=True, blank=True)
    po_box_address = models.BooleanField(
        default=False,
        help_text="The FCC address is a PO box: never counted inside a warning area, "
        "whatever fix is applied (set from the FCC record on each load)",
    )
    location = gis.PointField(srid=4326, null=True, blank=True)
    # Which county and ZIP area the location is in (FIPS code, ZCTA), for the map layer's
    # shaded areas: None until worked out after the location changes, "" if in none.
    area_county = models.CharField(max_length=5, null=True, blank=True)  # noqa: DJ001
    area_zip = models.CharField(max_length=5, null=True, blank=True)  # noqa: DJ001
    precision = models.CharField(
        max_length=8, choices=Precision.choices, blank=True, default=Precision.PENDING
    )
    geocode_source = models.CharField(max_length=20, blank=True, default="")
    geocoded_at = models.DateTimeField(null=True, blank=True)
    geocode_due = models.DateTimeField(
        null=True, blank=True, help_text="When to locate it (again); empty: nothing to do"
    )
    loaded_at = models.DateTimeField()

    class Meta:
        db_table = "uls_license"
        indexes = [
            # Plain indexes (not db_index=True, which adds a second, pattern-matching copy of
            # each that nothing here uses, rebuilt on every FCC load): exact callsign lookups
            # (map pop-ups, profiles) and the chosen states.
            models.Index(fields=["callsign"], name="uls_license_callsign"),
            models.Index(fields=["state"], name="uls_license_state"),
            # Every filed spelling of one address (Address problems' fixes and bulk actions
            # look them up by normalized address; without it each was a full scan).
            models.Index(
                fields=["norm_key"], name="uls_license_norm", condition=Q(norm_key__isnull=False)
            ),
            models.Index(
                fields=["geocode_due"],
                name="uls_license_due",
                condition=Q(geocode_due__isnull=False),
            ),
            # Licenses with no location, by ZIP code: People positions puts them at their ZIP
            # code centre (apps.whereabouts.resolve.fcc_fallback).
            models.Index(
                Substr("zip_code", 1, 5),
                name="uls_license_unlocated_zip",
                condition=Q(location__isnull=True),
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(precision__in=["", "address", "pinned", "zip", "none", "hidden"]),
                name="uls_license_precision",
            ),
            models.CheckConstraint(
                condition=Q(service__in=["amateur", "gmrs"]), name="uls_license_service"
            ),
        ]

    def __str__(self):
        return self.callsign

    @property
    def address_text(self):
        return format_address(self.street, self.po_box, self.city, self.state, self.zip_code)

    @property
    def maps_link(self):
        """(url, label): the address on Google Maps, or for a PO box its post office."""
        return address_links(
            self.street, self.po_box, self.city, self.state, self.zip_code, self.po_box_address
        )

    @property
    def maps_url(self):
        return self.maps_link[0]


class Inactive(models.Model):
    """The latest license of a callsign that has no active one (callsign checks; owner
    request 2026-12-21): cancelled, expired, terminated (revocations end here), pending legal
    status... From the same FCC files as uls_license; just the header, no name or address."""

    class Status(models.TextChoices):
        CANCELLED = "C", "Cancelled"
        EXPIRED = "E", "Expired"
        LEGAL = "L", "Pending legal status"
        PARENT = "P", "Parent station cancelled"
        TERMINATED = "T", "Terminated"
        TERM_PENDING = "X", "Termination pending"

    callsign = models.CharField(max_length=10)
    service = models.CharField(max_length=8, choices=Service.choices)
    status = models.CharField(max_length=1)
    usi = models.BigIntegerField()
    granted = models.DateField(null=True, blank=True)
    expires = models.DateField(null=True, blank=True)
    last_action = models.DateField(null=True, blank=True)
    loaded_at = models.DateTimeField()

    class Meta:
        db_table = "uls_inactive"
        constraints = [
            models.UniqueConstraint(fields=["callsign", "service"], name="uls_inactive_call"),
            models.CheckConstraint(
                condition=Q(service__in=["amateur", "gmrs"]), name="uls_inactive_service"
            ),
        ]

    def __str__(self):
        return f"{self.callsign} ({self.status})"


def maps_url(address):
    """A Google Maps search for an address (owner request 2026-12-17): a plain link, no key."""
    from urllib.parse import quote

    return f"https://www.google.com/maps/search/?api=1&query={quote(address)}" if address else ""


def post_office_maps_url(city, state, zip_code):
    """For a PO box (owner request 2026-12-17): a Google Maps search for the post office of
    its city and ZIP, "Bear, DE 19701 Post Office", to help find where the box is."""
    place = " ".join(p for p in (state, (zip_code or "")[:5]) if p)
    words = ", ".join(p for p in (city.strip(), place) if p)
    return maps_url(f"{words} Post Office") if words else ""


def address_links(street, po_box, city, state, zip_code, is_po_box):
    """(url, label) for an address's Google Maps link: the post office for a PO box."""
    if is_po_box:
        return post_office_maps_url(city, state, zip_code), "Find the post office"
    return maps_url(format_address(street, po_box, city, state, zip_code)), "Google Maps"


def format_address(street, po_box, city, state, zip_code):
    first = street or (f"PO Box {po_box}" if po_box else "")
    last = " ".join(p for p in (state, (zip_code or "")[:5]) if p)
    return ", ".join(p for p in (first, city, last) if p)


class Geocode(models.Model):
    """Where a normalized address is, as found by a geocoder: the cache that saves asking
    again. A miss is kept too, with when to try again (Config → ULS, default 90 days)."""

    norm_key = models.UUIDField(primary_key=True)
    normalized = models.CharField(max_length=250)
    location = gis.PointField(srid=4326, null=True, blank=True, spatial_index=False)
    provider = models.CharField(max_length=20, blank=True, default="")
    matched = models.CharField(
        max_length=250, blank=True, default="", help_text="The address the geocoder matched"
    )
    looked_up_at = models.DateTimeField()
    retry_after = models.DateTimeField(null=True, blank=True)
    tries = models.PositiveSmallIntegerField(default=1)

    class Meta:
        db_table = "uls_geocode"

    def __str__(self):
        return self.normalized


class AddressOverride(models.Model):
    """An administrator's fix for an address as filed with the FCC (owner request
    2026-12-17: some people just enter bad data). Applied on every refresh while the FCC
    record still has that address; once the licensee corrects it there, it goes unused."""

    class Action(models.TextChoices):
        CORRECT = "correct", "Corrected address"
        PIN = "pin", "Pinned on the map"
        ZIP = "zip", "ZIP code centre accepted"
        HIDE = "hide", "Left off the map"
        # Owner request 2026-12-17: dismissed from Address problems, nothing else changes:
        # geocoding carries on as if there were no fix.
        IGNORE = "ignore", "Ignored (left as it is)"

    raw_key = models.UUIDField(unique=True)
    address = models.CharField(max_length=250, help_text="As filed with the FCC")
    action = models.CharField(max_length=8, choices=Action.choices)
    corrected = models.CharField(max_length=250, blank=True, default="")
    location = gis.PointField(srid=4326, null=True, blank=True, spatial_index=False)
    note = models.CharField(max_length=200, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "uls_address_override"
        constraints = [
            models.CheckConstraint(
                condition=Q(action__in=["correct", "pin", "zip", "hide", "ignore"]),
                name="uls_address_override_action",
            ),
            models.CheckConstraint(
                condition=~Q(action="correct") | ~Q(corrected=""),
                name="uls_address_override_corrected",
            ),
            models.CheckConstraint(
                condition=~Q(action="pin") | Q(location__isnull=False),
                name="uls_address_override_pin",
            ),
        ]

    def __str__(self):
        return self.address


class Run(models.Model):
    """One refresh or geocoding run (FR-26): what it did, how long it took, how it ended."""

    class Kind(models.TextChoices):
        FULL = "full", "Full file"
        DAILY = "daily", "Daily changes"
        GEOCODE = "geocode", "Geocoding"
        AREAS = "areas", "Boundaries"
        TIGER = "tiger", "Local geocoder data"
        LOOKUP = "lookup", "Manual lookup"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        OK = "ok", "Succeeded"
        FAILED = "failed", "Failed"

    kind = models.CharField(max_length=8, choices=Kind.choices)
    service = models.CharField(
        max_length=8, choices=Service.choices, blank=True, default="", help_text="Empty: all"
    )
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=120, blank=True, default="", help_text="File and date")
    counts = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "uls_run"
        indexes = [models.Index(fields=["-started_at"], name="uls_run_started")]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["full", "daily", "geocode", "areas", "tiger", "lookup"]),
                name="uls_run_kind",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["running", "ok", "failed"]), name="uls_run_status"
            ),
        ]

    def __str__(self):
        return f"{self.kind} {self.started_at:%Y-%m-%d %H:%M}"

    @property
    def file_modified(self):
        """The FCC file's Last-Modified time, for the runs that loaded one."""
        from datetime import datetime

        try:
            return datetime.fromisoformat(self.counts.get("file_modified") or "")
        except (AttributeError, ValueError):
            return None

    @property
    def seconds(self):
        if self.finished_at is None:
            return None
        return round((self.finished_at - self.started_at).total_seconds())


class Area(models.Model):
    """County and ZIP code (ZCTA) boundaries, from the Census Bureau's generalized boundary
    files, for the operators map layer's shaded areas (owner request 2026-12-17). geom is
    lightly simplified (counting and close-up drawing); geom_coarse much more (zoomed out)."""

    class Kind(models.TextChoices):
        COUNTY = "county", "County"
        ZIP = "zip", "ZIP code"

    kind = models.CharField(max_length=6, choices=Kind.choices)
    code = models.CharField(max_length=5, help_text="County FIPS code, or the ZIP code")
    name = models.CharField(max_length=120)
    state = models.CharField(max_length=2, blank=True, default="")
    geom = gis.MultiPolygonField(srid=4326)
    geom_coarse = gis.MultiPolygonField(srid=4326, null=True, blank=True, spatial_index=False)

    class Meta:
        db_table = "uls_area"
        constraints = [
            models.UniqueConstraint(fields=["kind", "code"], name="uls_area_kind_code"),
            models.CheckConstraint(condition=Q(kind__in=["county", "zip"]), name="uls_area_kind"),
        ]

    def __str__(self):
        return self.name
