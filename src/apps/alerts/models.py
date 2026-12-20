"""NWS data: offices/CWAs, alert event types, alerts and their versions, text products, LSRs.

Geometry is stored as geometry(..., 4326) (lon/lat, WGS 84) with GiST indexes; distance
calculations cast to geography where accuracy matters (e.g. FR-87 nautical miles).
"""

from django.conf import settings
from django.contrib.gis.db import models as gis
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex, GistIndex
from django.db import models
from django.db.models import Q

from apps.core.models import AuditModel


class Office(models.Model):
    """An NWS Weather Forecast Office / County Warning Area (FR-36)."""

    code = models.CharField(max_length=4, primary_key=True, help_text='e.g. "BMX"')
    name = models.CharField(max_length=100)
    states = ArrayField(
        models.CharField(max_length=2),
        default=list,
        blank=True,
        help_text="States the CWA covers; drives the alerts area= query",
    )
    timezone = models.CharField(max_length=40, blank=True, default="")
    boundary = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)
    is_selected = models.BooleanField(default=False, help_text="Poll and relay this CWA.")
    is_primary = models.BooleanField(default=False, help_text="Exactly one selected CWA.")
    is_listed = models.BooleanField(
        default=True,
        help_text="Shown in Config → CWAs. Removing an office that has history (alerts, "
        "products, reports) unlists it instead of deleting it; adding it again relists it.",
    )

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
            models.CheckConstraint(
                condition=Q(is_listed=True) | Q(is_selected=False),
                name="alerts_office_selected_is_listed",
            ),
        ]
        indexes = [GistIndex(fields=["boundary"], name="alerts_office_boundary_gist")]

    def __str__(self):
        return self.code


class Zone(models.Model):
    """Cache of NWS zones (UGC codes) and their shapes.

    Zone-based alerts arrive without geometry, only UGC codes; their map polygon is the
    union of these shapes. Geometry is fetched lazily from /zones/{type}/{id}.
    """

    class ZoneType(models.TextChoices):
        COUNTY = "county"
        FORECAST = "forecast"
        FIRE = "fire"
        MARINE = "marine"

    ugc = models.CharField(max_length=6, primary_key=True, help_text='e.g. "ALC073", "ALZ024"')
    name = models.CharField(max_length=100, blank=True, default="")
    zone_type = models.CharField(max_length=10, choices=ZoneType.choices)
    state = models.CharField(max_length=2, blank=True, default="")
    cwa = models.CharField(max_length=4, blank=True, default="", help_text="Responsible office")
    geom = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "alerts_zone"
        constraints = [
            models.CheckConstraint(
                condition=Q(zone_type__in=["county", "forecast", "fire", "marine"]),
                name="alerts_zone_type",
            ),
        ]
        indexes = [
            models.Index(fields=["cwa"], name="alerts_zone_cwa_idx"),
            GistIndex(fields=["geom"], name="alerts_zone_geom_gist"),
        ]

    def __str__(self):
        return self.ugc


class EventType(AuditModel):
    """NWS alert event type, e.g. "Tornado Warning" (FR-35 filter axis).

    emoji (FR-112) and color_hex (FR-88) are admin-editable in Config → Map → Event types.
    color_hex is seeded from NWS's hazard map colours (data/nws_hazard_colors.json, which
    stays the "NWS default" to reset to); blank means the generic default grey.
    New types seen in the feed are inserted automatically, so filters can reference them.
    """

    name = models.CharField(max_length=100, unique=True)
    phenomenon = models.CharField(max_length=2, blank=True, default="", help_text="VTEC, e.g. TO")
    significance = models.CharField(
        max_length=1, blank=True, default="", help_text="VTEC: W, A, Y, S, ..."
    )
    emoji = models.CharField(max_length=32, blank=True, default="")
    color_hex = models.CharField(
        max_length=7, blank=True, default="", help_text="Map colour, #RRGGBB"
    )
    priority = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="NWS display priority (1 = highest)"
    )

    class MapMode(models.TextChoices):
        AUTO = "auto", "Radar (auto: velocity for tornado types, else reflectivity)"
        HEAT = "heat", "City temperatures: heat (heat index, forecast high)"
        COLD = "cold", "City temperatures: cold (wind chill, forecast low)"
        PLAIN = "plain", "Plain map (no radar, no temperatures)"

    map_mode = models.CharField(
        max_length=5, choices=MapMode.choices, default=MapMode.AUTO,
        help_text="What the Slack map shows under/around the alert area",
    )  # fmt: skip
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "alerts_event_type"
        constraints = [
            models.CheckConstraint(
                condition=Q(map_mode__in=["auto", "heat", "cold", "plain"]),
                name="alerts_event_type_map_mode",
            ),
            models.CheckConstraint(
                condition=Q(color_hex="") | Q(color_hex__regex=r"^#[0-9A-F]{6}$"),
                name="alerts_event_type_color_hex",
            ),
        ]

    def __str__(self):
        return self.name


class RealAlerts(models.Manager):
    """NWS alerts only: test warnings (Config → Slack Streams → Test warnings) are left out
    of history, statistics, playback and the relay. Alert.with_tests includes them."""

    def get_queryset(self):
        return super().get_queryset().filter(is_test=False)


class Alert(models.Model):
    """One NWS alert lineage, e.g. one VTEC event (FR-38). Versions hang off it.

    event_key: "O.NEW"-independent VTEC key "KBMX.TO.W.0042.2026" when the alert has VTEC,
    otherwise the CAP identifier of the first message. Current state (status, geometry,
    times) is denormalized here from the latest version so map/relay queries never touch
    the version history.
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
    latest_version = models.ForeignKey(
        "AlertVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    # A test warning an administrator drew around a spot (owner request 2026-12-19): seen
    # only by them, or by every signed-in person when test_public; always marked TEST.
    is_test = models.BooleanField(default=False)
    test_public = models.BooleanField(default=False)
    test_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )  # fmt: skip

    objects = RealAlerts()
    with_tests = models.Manager()  # noqa: DJ012  a manager, not a field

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

    @property
    def warning_id(self):
        """The VTEC event ID without the year, e.g. "KBMX.TO.W.0042" ("" without VTEC)."""
        if self.vtec_etn is None or not self.vtec_phenomenon:
            return ""
        return ".".join(self.event_key.split(".")[:4])


class AlertVersion(models.Model):
    """Every CAP message received for an alert (FR-38/39).

    Not partitioned (DBA decision): volume is small, and real foreign keys to it
    (alerts_alert.latest_version, slack_post.alert_version) matter more.
    """

    class MessageType(models.TextChoices):
        ALERT = "Alert"
        UPDATE = "Update"
        CANCEL = "Cancel"

    class Source(models.TextChoices):
        API = "api", "api.weather.gov"
        NWWS = "nwws", "NWWS-OI"

    alert = models.ForeignKey(
        Alert, on_delete=models.PROTECT, related_name="versions", db_index=False
    )
    sent_at = models.DateTimeField()
    cap_id = models.CharField(
        max_length=200, unique=True, help_text="api.weather.gov alert id (URN)"
    )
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
    source = models.CharField(
        max_length=4, choices=Source.choices, default=Source.API,
        help_text="Feed it came from; an NWWS-OI message and its API copy are both kept",
    )  # fmt: skip

    class Meta:
        db_table = "alerts_alert_version"
        constraints = [
            models.CheckConstraint(
                condition=Q(message_type__in=["Alert", "Update", "Cancel"]),
                name="alerts_alert_version_message_type",
            ),
            models.CheckConstraint(
                condition=Q(source__in=["api", "nwws"]), name="alerts_alert_version_source"
            ),
        ]
        indexes = [
            models.Index(fields=["alert", "-sent_at"], name="alerts_alert_version_alert_idx"),
            GistIndex(fields=["geom"], name="alerts_alert_version_geom_gist"),
            GinIndex(fields=["affected_zones"], name="alerts_alert_version_zones_gin"),
        ]


class TextProduct(models.Model):
    """An NWS text product fetched from /products (LSR, HWO, AHD; FR-37, FR-121, FR-122).

    Office products (LSR, HWO, FTM, PNS) belong to one office. An Area Hydrologic Discussion
    comes from the National Water Center (no office row): attn_offices lists the forecast
    offices it names ("ATTN...WFO...BMX...HUN").
    """

    product_id = models.CharField(max_length=100, unique=True, help_text="api.weather.gov id")
    product_type = models.CharField(max_length=3, help_text='"LSR", "HWO", "AHD", ...')
    office = models.ForeignKey(
        Office, on_delete=models.PROTECT, related_name="text_products", null=True, blank=True
    )
    attn_offices = ArrayField(
        models.CharField(max_length=3),
        default=list,
        blank=True,
        help_text="Forecast offices a national product names (AHD)",
    )
    issued_at = models.DateTimeField()
    product_text = models.TextField()
    received_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_text_product"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(office__isnull=False) | models.Q(product_type="AHD"),
                name="alerts_text_product_office_ck",
                violation_error_message="Only a national product (AHD) has no office.",
            ),
        ]
        indexes = [
            models.Index(
                fields=["office", "product_type", "-issued_at"],
                name="alerts_text_product_lookup_idx",
            ),
        ]


class GraphicalOutlook(models.Model):
    """An office's Graphical Hazardous Weather Outlook (FR-121): for each hazard (severe
    storms, tornado, lightning, excessive rain, wind, fog, fire weather, cold, winter storm)
    and each of the next 7 days, the highest risk level (0-4) in the office's area, with
    weather.gov's risk map for it. Most offices publish one; several (BMX since autumn
    2025) no longer issue the text HWO. One row per office, replaced when it changes.

    hazards: [{"name", "days": [{"label", "date", "level", "color", "definition",
    "image"}]}]; legend: weather.gov's legend.json, kept for when only the outlook changes.
    """

    office = models.OneToOneField(
        Office, on_delete=models.CASCADE, primary_key=True, related_name="graphical_outlook"
    )
    generated_at = models.DateTimeField(help_text="When weather.gov generated it")
    hazards = models.JSONField(default=list)
    legend = models.JSONField(default=dict, blank=True)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_graphical_outlook"


class SurfaceObservation(models.Model):
    """The latest observation from an ASOS/AWOS station in the selected CWAs (FR-58), for the
    map. One row per station, replaced each poll; stations not heard from in a few hours are
    dropped. Units as spotters use them: °F, knots, statute miles."""

    station = models.CharField(max_length=10, primary_key=True, help_text='e.g. "BHM"')
    name = models.CharField(max_length=100, blank=True, default="")
    location = gis.PointField(srid=4326, spatial_index=False)
    observed_at = models.DateTimeField()
    temp_f = models.FloatField(null=True, blank=True)
    dewpoint_f = models.FloatField(null=True, blank=True)
    wind_dir = models.SmallIntegerField(null=True, blank=True, help_text="Degrees, from")
    wind_kt = models.SmallIntegerField(null=True, blank=True)
    gust_kt = models.SmallIntegerField(null=True, blank=True)
    visibility_mi = models.FloatField(null=True, blank=True)
    sky = models.CharField(max_length=60, blank=True, default="", help_text='"BKN070 OVC080"')
    weather = models.CharField(max_length=60, blank=True, default="", help_text='"-RA BR"')
    raw = models.CharField(max_length=400, blank=True, default="", help_text="The METAR")
    source = models.CharField(max_length=4, help_text='"iem" or "nws"')
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_surface_obs"
        constraints = [
            models.CheckConstraint(
                condition=Q(source__in=["iem", "nws"]), name="alerts_surface_obs_source"
            ),
        ]


class RiverGauge(models.Model):
    """A river or stream gauge in the selected CWAs, with its latest observed and forecast
    stage and flood category, from the National Water Prediction Service (FR-59). Flood
    stages come from the gauge's own record, fetched when someone opens it (kept a day)."""

    lid = models.CharField(max_length=8, primary_key=True, help_text='NWS id, e.g. "ABDM6"')
    name = models.CharField(max_length=200)
    wfo = models.CharField(max_length=4, blank=True, default="")
    location = gis.PointField(srid=4326, spatial_index=False)
    stage_unit = models.CharField(max_length=8, blank=True, default="")
    flow_unit = models.CharField(max_length=8, blank=True, default="")
    observed_stage = models.FloatField(null=True, blank=True)
    observed_flow = models.FloatField(null=True, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    observed_category = models.CharField(max_length=20, blank=True, default="")
    forecast_stage = models.FloatField(null=True, blank=True)
    forecast_at = models.DateTimeField(null=True, blank=True)
    forecast_category = models.CharField(max_length=20, blank=True, default="")
    flood_stages = models.JSONField(
        default=dict, blank=True, help_text='{"action": 12, "minor": 13, ...} in stage_unit'
    )
    details_at = models.DateTimeField(null=True, blank=True)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_river_gauge"


class NwrTransmitter(models.Model):
    """A NOAA Weather Radio transmitter (FR-54), from NWS's county coverage listing. The
    whole national list is kept (about a thousand), replaced on each fetch."""

    class Status(models.TextChoices):
        NORMAL = "normal", "Normal"
        DEGRADED = "degraded", "Degraded"
        OUT_OF_SERVICE = "out_of_service", "Out of service"

    callsign = models.CharField(max_length=8, primary_key=True, help_text='e.g. "KIH54"')
    site_name = models.CharField(max_length=100, help_text='e.g. "Birmingham"')
    site_location = models.CharField(max_length=100, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")
    frequency_mhz = models.DecimalField(max_digits=6, decimal_places=3)
    location = gis.PointField(srid=4326, spatial_index=False, null=True, blank=True)
    power_watts = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NORMAL)
    office = models.CharField(
        max_length=60, blank=True, default="", help_text='Programming office, "Birmingham, AL"'
    )
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_nwr_transmitter"
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["normal", "degraded", "out_of_service"]),
                name="alerts_nwr_transmitter_status",
            ),
        ]

    def __str__(self):
        return f"{self.callsign} {self.frequency_mhz}"


class NwrCoverage(models.Model):
    """One county a NOAA Weather Radio transmitter broadcasts for (FR-54). part is blank when
    it covers the whole county, else which part ("Northwest", "W 1/2")."""

    transmitter = models.ForeignKey(
        NwrTransmitter, on_delete=models.CASCADE, related_name="coverage"
    )
    county = models.CharField(max_length=6, help_text='County UGC, e.g. "ALC073"')
    same_code = models.CharField(max_length=6, help_text='SAME code for radios, e.g. "001073"')
    county_name = models.CharField(max_length=60)
    part = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        db_table = "alerts_nwr_coverage"
        constraints = [
            models.UniqueConstraint(
                fields=["transmitter", "same_code"], name="alerts_nwr_coverage_uniq"
            ),
        ]
        indexes = [models.Index(fields=["county"], name="alerts_nwr_coverage_county_idx")]


class LocalStormReport(models.Model):
    """One report parsed out of an LSR text product (FR-37).

    The same report reappears in later summary and corrected LSR products. report_key
    identifies it across products: a hash of office, event time and location text (not
    magnitude, type or remarks, which corrections commonly change). A repeat with no
    changes is ignored; a correction updates the row in place, bumps `revision`, sets
    `corrected_at`, and points `text_product` at the correcting product.
    Limitation: a correction that changes the event time or location text can't be
    matched, so it arrives as a new report.
    """

    text_product = models.ForeignKey(
        TextProduct,
        on_delete=models.PROTECT,
        related_name="storm_reports",
        help_text="Latest product that supplied this report's current values",
    )
    first_text_product = models.ForeignKey(
        TextProduct, on_delete=models.PROTECT, related_name="+", help_text="First seen in"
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
    report_key = models.CharField(max_length=64, unique=True)
    revision = models.PositiveSmallIntegerField(default=1)
    corrected_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_local_storm_report"
        indexes = [
            models.Index(fields=["office", "-event_at"], name="alerts_lsr_office_event_idx"),
            GistIndex(fields=["geom"], name="alerts_lsr_geom_gist"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(revision__gte=1), name="alerts_lsr_revision_positive"
            ),
            models.CheckConstraint(
                condition=Q(revision=1, corrected_at__isnull=True)
                | Q(revision__gt=1, corrected_at__isnull=False),
                name="alerts_lsr_corrected_at_matches_revision",
            ),
        ]


class SpcProduct(models.Model):
    """One issuance of an SPC product (FR-57): a Day 1–3 convective outlook, Day 4–8
    outlook, fire weather outlook, or a Mesoscale Discussion.

    series_key identifies one Valid period (e.g. "D1-2026-11-30T01:00" for the 01Z Day 1);
    each Valid period is one Slack post, and a re-sent/corrected product for the same Valid
    period updates it. MDs are a series of one ("MD-2475").
    overlap_offices / max_category / details are computed at ingest against the CWAs that
    were selected then.
    """

    class Kind(models.TextChoices):
        D1 = "D1", "Day 1 Convective Outlook"
        D2 = "D2", "Day 2 Convective Outlook"
        D3 = "D3", "Day 3 Convective Outlook"
        D48 = "D48", "Day 4–8 Convective Outlook"
        MD = "MD", "Mesoscale Discussion"
        FW1 = "FW1", "Day 1 Fire Weather Outlook"
        FW2 = "FW2", "Day 2 Fire Weather Outlook"

    kind = models.CharField(max_length=3, choices=Kind.choices)
    series_key = models.CharField(max_length=40)
    issued_at = models.DateTimeField()
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_to = models.DateTimeField(null=True, blank=True)
    md_number = models.PositiveIntegerField(null=True, blank=True)
    forecaster = models.CharField(max_length=100, blank=True, default="")
    geom = gis.MultiPolygonField(srid=4326, spatial_index=False, null=True, blank=True)
    overlap_offices = ArrayField(models.CharField(max_length=4), default=list, blank=True)
    max_category = models.CharField(max_length=10, blank=True, default="")
    details = models.JSONField(default=dict, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    source_url = models.URLField(max_length=300)
    received_at = models.DateTimeField()

    class Meta:
        db_table = "alerts_spc_product"
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["D1", "D2", "D3", "D48", "MD", "FW1", "FW2"]),
                name="alerts_spc_product_kind",
            ),
            models.UniqueConstraint(
                fields=["kind", "series_key", "issued_at"], name="alerts_spc_product_issuance_uniq"
            ),
            models.UniqueConstraint(
                fields=["md_number"], condition=Q(kind="MD"), name="alerts_spc_product_md_uniq"
            ),
        ]
        indexes = [
            models.Index(
                fields=["kind", "series_key", "-issued_at"], name="alerts_spc_product_series_idx"
            ),
            GistIndex(fields=["geom"], name="alerts_spc_product_geom_gist"),
        ]

    def __str__(self):
        return f"{self.kind} {self.series_key} {self.issued_at:%Y-%m-%d %H:%MZ}"


class NwwsConfig(AuditModel):
    """NWWS-OI login (single row, id = 1). NWWS-OI pushes NWS products seconds after issue;
    api.weather.gov keeps polling as the fallback. Set in Config → Polling → NWWS-OI."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    is_enabled = models.BooleanField(default=False)
    username = models.CharField(max_length=100, blank=True, default="")
    # Ciphertext, encrypted by the application with FIELD_ENCRYPTION_KEY. Never plain text.
    password_encrypted = models.TextField(blank=True, default="")
    server = models.CharField(max_length=100, default="nwws-oi.weather.gov")
    # Bot delivery: post a new warning's text at once and edit its map in a few seconds
    # later, instead of holding the post until the map is drawn.
    text_first = models.BooleanField(default=False)

    class Meta:
        db_table = "alerts_nwws_config"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="alerts_nwws_config_singleton")
        ]

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(id=1)[0]
