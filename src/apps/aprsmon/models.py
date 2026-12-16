"""The APRS monitor's own database (FR-167, FR-170). Installed only by the monitor's settings
(spotter.settings.aprs) and the test settings, never by the app's, so the app's database
never gets these tables.

Everything here can be rebuilt by listening again, so the busy tables are UNLOGGED (no
write-ahead log; emptied after a crash, refilled within minutes) and the database is left
out of backups. See the migration for the storage settings.
"""

from django.contrib.gis.db import models
from django.contrib.postgres.fields import ArrayField

HISTORY_MODES = ("full", "latest", "off")


class Site(models.Model):
    """One app site that uses this monitor, identified by its API key (FR-168)."""

    name = models.CharField(max_length=60, unique=True)
    key_hash = models.CharField(max_length=64, unique=True)  # sha256 hex of the key
    key_prefix = models.CharField(max_length=12)  # shown to tell keys apart, never the key
    config = models.JSONField(default=dict)
    config_version = models.CharField(max_length=64, blank=True, default="")
    area = models.MultiPolygonField(srid=4326, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "aprsmon_site"

    def __str__(self):
        return self.name


class Station(models.Model):
    """The latest of each station, object or item heard inside a site's area (UNLOGGED).

    callsign is the sender's callsign-SSID, or an object's or item's name (owner = sender).
    """

    callsign = models.CharField(max_length=9, primary_key=True)
    owner = models.CharField(max_length=9, blank=True, default="")
    location = models.PointField(srid=4326)
    kind = models.CharField(max_length=12)
    packet_kind = models.CharField(max_length=12)
    symbol = models.CharField(max_length=2, blank=True, default="")
    course = models.SmallIntegerField(null=True, blank=True)
    speed_kt = models.FloatField(null=True, blank=True)
    altitude_ft = models.IntegerField(null=True, blank=True)
    ambiguity = models.SmallIntegerField(default=0)
    phg = models.CharField(max_length=4, blank=True, default="")
    comment = models.CharField(max_length=200, blank=True, default="")
    status_text = models.CharField(max_length=200, blank=True, default="")
    freq = models.CharField(max_length=10, blank=True, default="")
    tone = models.CharField(max_length=5, blank=True, default="")
    offset_khz = models.SmallIntegerField(null=True, blank=True)
    mice_status = models.CharField(max_length=12, blank=True, default="")
    device = models.CharField(max_length=40, blank=True, default="")
    via_rf = models.BooleanField(default=False)
    igate = models.CharField(max_length=9, blank=True, default="")
    first_heard = models.DateTimeField()
    last_heard = models.DateTimeField()
    last_moved = models.DateTimeField(null=True, blank=True)
    # Learned state for power and coverage signs (FR-179, phase 4).
    beacon_interval_s = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = "aprsmon_station"
        # No index on last_heard (it changes on every update): with only the primary key and
        # the location's GiST index, a station that didn't move is updated in place (HOT).


class Position(models.Model):
    """Position history (UNLOGGED hourly partitions on heard_at; hand-written DDL).

    A row only when the station moved more than 50 m, or every 10 minutes if it didn't.
    Old hours are dropped whole, never deleted row by row.
    """

    pk = models.CompositePrimaryKey("callsign", "heard_at")
    callsign = models.CharField(max_length=9)
    heard_at = models.DateTimeField()
    location = models.PointField(srid=4326)
    course = models.SmallIntegerField(null=True)
    speed_kt = models.FloatField(null=True)
    altitude_ft = models.IntegerField(null=True)

    class Meta:
        db_table = "aprsmon_position"
        managed = False


class HourCount(models.Model):
    """What's in the feed (FR-171): packets per hour, by site area and category (UNLOGGED).

    site is null for packets with no known position. history_rows is how many rows full
    history would have written, counted even in Measure only, for the size estimate.
    """

    hour = models.DateTimeField()
    site = models.ForeignKey(Site, null=True, blank=True, on_delete=models.CASCADE)
    packet_kind = models.CharField(max_length=12)
    station_kind = models.CharField(max_length=12)
    via_rf = models.BooleanField()
    packets = models.IntegerField(default=0)
    history_rows = models.IntegerField(default=0)
    first_at = models.DateTimeField(null=True)  # first packet counted in this row

    class Meta:
        db_table = "aprsmon_hour_count"
        constraints = [
            models.UniqueConstraint(
                fields=["hour", "site", "packet_kind", "station_kind", "via_rf"],
                name="aprsmon_hour_count_uniq",
                nulls_distinct=False,
            )
        ]


class Recent(models.Model):
    """The last 500 raw lines, in one row rewritten each flush (UNLOGGED). The only raw text
    kept anywhere; each entry is [line, [site ids] or null]."""

    id = models.SmallIntegerField(primary_key=True, default=1)
    lines = models.JSONField(default=list)
    updated_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "aprsmon_recent"


class Monitor(models.Model):
    """The listener's state, one row, for the API's status."""

    id = models.SmallIntegerField(primary_key=True, default=1)
    connected = models.BooleanField(default=False)
    server = models.CharField(max_length=100, blank=True, default="")
    filter = models.TextField(blank=True, default="")
    packets_per_second = models.FloatField(default=0)
    last_packet_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(null=True)
    db_bytes = models.BigIntegerField(default=0)
    capped_at = models.DateTimeField(null=True)  # size cap hit: last position only until +24 h
    detail = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "aprsmon_monitor"

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(id=1)[0]


class Message(models.Model):
    """APRS messages and bulletins kept for the sites that asked (FR-175 to FR-177; UNLOGGED).

    A message is kept when it's to a watched callsign, or to or from someone who opted in;
    a bulletin when its sender was last heard inside a site's area, or is watched. A sender's
    retries (same sender, addressee, message number and text) are one row: heard_count and
    last_heard go up. site_ids: which sites it was kept for. Deleted after the retention.
    """

    id = models.BigAutoField(primary_key=True)
    key = models.CharField(max_length=32, unique=True)  # retries merge on this
    kind = models.CharField(max_length=8)  # message / bulletin
    source = models.CharField(max_length=9)
    addressee = models.CharField(max_length=9)
    text = models.CharField(max_length=200)
    msgno = models.CharField(max_length=5, blank=True, default="")
    via_rf = models.BooleanField(default=False)
    igate = models.CharField(max_length=9, blank=True, default="")
    first_heard = models.DateTimeField()
    last_heard = models.DateTimeField()
    heard_count = models.IntegerField(default=1)
    site_ids = ArrayField(models.IntegerField(), default=list)

    class Meta:
        db_table = "aprsmon_message"
        indexes = [models.Index(fields=["last_heard"], name="aprsmon_message_last_heard")]
