"""The APRS monitor's database (FR-167, FR-170): its own database, never the app's.

Everything here can be rebuilt by listening again, so the busy tables are UNLOGGED (no
write-ahead log, so no WAL churn on a shared Postgres; emptied after a crash, refilled within
minutes). The two tables updated in place every few seconds (latest stations, hourly counts)
leave free space on each page (fillfactor 70) for in-place updates and are vacuumed after
2% of their rows change rather than the default 20%. Position history is hand-written DDL:
partitioned by hour, each partition created UNLOGGED by apps.aprsmon.partitions and dropped
whole when it ages out, so nothing is deleted row by row.
"""

import django.contrib.gis.db.models.fields
import django.db.models.deletion
from django.db import migrations, models


STORAGE_SQL = """
ALTER TABLE aprsmon_station SET UNLOGGED;
ALTER TABLE aprsmon_station SET (
    fillfactor = 70,
    autovacuum_vacuum_scale_factor = 0.02,
    autovacuum_analyze_scale_factor = 0.05,
    autovacuum_vacuum_cost_limit = 1000
);
ALTER TABLE aprsmon_hour_count SET UNLOGGED;
ALTER TABLE aprsmon_hour_count SET (
    fillfactor = 70,
    autovacuum_vacuum_scale_factor = 0.02,
    autovacuum_vacuum_cost_limit = 1000
);
ALTER TABLE aprsmon_recent SET UNLOGGED;

CREATE TABLE aprsmon_position (
    callsign    varchar(9)            NOT NULL,
    heard_at    timestamptz           NOT NULL,
    location    geometry(Point, 4326) NOT NULL,
    course      smallint              NULL,
    speed_kt    double precision      NULL,
    altitude_ft integer               NULL,
    CONSTRAINT aprsmon_position_pkey PRIMARY KEY (callsign, heard_at)
) PARTITION BY RANGE (heard_at);
"""
REVERSE_SQL = """
DROP TABLE aprsmon_position;
ALTER TABLE aprsmon_recent SET LOGGED;
ALTER TABLE aprsmon_hour_count SET LOGGED;
ALTER TABLE aprsmon_station SET LOGGED;
"""


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='Position',
            fields=[
                ('pk', models.CompositePrimaryKey('callsign', 'heard_at', blank=True, editable=False, primary_key=True, serialize=False)),
                ('callsign', models.CharField(max_length=9)),
                ('heard_at', models.DateTimeField()),
                ('location', django.contrib.gis.db.models.fields.PointField(srid=4326)),
                ('course', models.SmallIntegerField(null=True)),
                ('speed_kt', models.FloatField(null=True)),
                ('altitude_ft', models.IntegerField(null=True)),
            ],
            options={
                'db_table': 'aprsmon_position',
                'managed': False,
            },
        ),
        migrations.CreateModel(
            name='Monitor',
            fields=[
                ('id', models.SmallIntegerField(default=1, primary_key=True, serialize=False)),
                ('connected', models.BooleanField(default=False)),
                ('server', models.CharField(blank=True, default='', max_length=100)),
                ('filter', models.TextField(blank=True, default='')),
                ('packets_per_second', models.FloatField(default=0)),
                ('last_packet_at', models.DateTimeField(null=True)),
                ('started_at', models.DateTimeField(null=True)),
                ('updated_at', models.DateTimeField(null=True)),
                ('db_bytes', models.BigIntegerField(default=0)),
                ('capped_at', models.DateTimeField(null=True)),
                ('detail', models.CharField(blank=True, default='', max_length=200)),
            ],
            options={
                'db_table': 'aprsmon_monitor',
            },
        ),
        migrations.CreateModel(
            name='Recent',
            fields=[
                ('id', models.SmallIntegerField(default=1, primary_key=True, serialize=False)),
                ('lines', models.JSONField(default=list)),
                ('updated_at', models.DateTimeField(null=True)),
            ],
            options={
                'db_table': 'aprsmon_recent',
            },
        ),
        migrations.CreateModel(
            name='Site',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=60, unique=True)),
                ('key_hash', models.CharField(max_length=64, unique=True)),
                ('key_prefix', models.CharField(max_length=12)),
                ('config', models.JSONField(default=dict)),
                ('config_version', models.CharField(blank=True, default='', max_length=64)),
                ('area', django.contrib.gis.db.models.fields.MultiPolygonField(blank=True, null=True, srid=4326)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('last_seen_at', models.DateTimeField(blank=True, null=True)),
            ],
            options={
                'db_table': 'aprsmon_site',
            },
        ),
        migrations.CreateModel(
            name='Station',
            fields=[
                ('callsign', models.CharField(max_length=9, primary_key=True, serialize=False)),
                ('owner', models.CharField(blank=True, default='', max_length=9)),
                ('location', django.contrib.gis.db.models.fields.PointField(srid=4326)),
                ('kind', models.CharField(max_length=12)),
                ('packet_kind', models.CharField(max_length=12)),
                ('symbol', models.CharField(blank=True, default='', max_length=2)),
                ('course', models.SmallIntegerField(blank=True, null=True)),
                ('speed_kt', models.FloatField(blank=True, null=True)),
                ('altitude_ft', models.IntegerField(blank=True, null=True)),
                ('ambiguity', models.SmallIntegerField(default=0)),
                ('phg', models.CharField(blank=True, default='', max_length=4)),
                ('comment', models.CharField(blank=True, default='', max_length=200)),
                ('status_text', models.CharField(blank=True, default='', max_length=200)),
                ('freq', models.CharField(blank=True, default='', max_length=10)),
                ('tone', models.CharField(blank=True, default='', max_length=5)),
                ('offset_khz', models.SmallIntegerField(blank=True, null=True)),
                ('mice_status', models.CharField(blank=True, default='', max_length=12)),
                ('device', models.CharField(blank=True, default='', max_length=40)),
                ('via_rf', models.BooleanField(default=False)),
                ('igate', models.CharField(blank=True, default='', max_length=9)),
                ('first_heard', models.DateTimeField()),
                ('last_heard', models.DateTimeField()),
                ('last_moved', models.DateTimeField(blank=True, null=True)),
                ('beacon_interval_s', models.IntegerField(blank=True, null=True)),
            ],
            options={
                'db_table': 'aprsmon_station',
            },
        ),
        migrations.CreateModel(
            name='HourCount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('hour', models.DateTimeField()),
                ('packet_kind', models.CharField(max_length=12)),
                ('station_kind', models.CharField(max_length=12)),
                ('via_rf', models.BooleanField()),
                ('packets', models.IntegerField(default=0)),
                ('history_rows', models.IntegerField(default=0)),
                ('first_at', models.DateTimeField(null=True)),
                ('site', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to='aprsmon.site')),
            ],
            options={
                'db_table': 'aprsmon_hour_count',
                'constraints': [models.UniqueConstraint(fields=('hour', 'site', 'packet_kind', 'station_kind', 'via_rf'), name='aprsmon_hour_count_uniq', nulls_distinct=False)],
            },
        ),
        migrations.RunSQL(STORAGE_SQL, reverse_sql=REVERSE_SQL),
    ]
