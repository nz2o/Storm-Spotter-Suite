"""The APRS monitor (FR-167 to FR-171): the listener's processing and writes, housekeeping,
the filter, and the site-key API. The socket is never opened: lines are fed in directly."""

import io
import json
from datetime import timedelta

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.management import call_command
from django.utils import timezone

from apps.aprsmon import limits, listen, partitions
from apps.aprsmon.keys import hash_key
from apps.aprsmon.models import HourCount, Monitor, Position, Recent, Site, Station

pytestmark = [pytest.mark.django_db, pytest.mark.urls("spotter.urls_aprs")]

ALABAMA = MultiPolygon(Polygon.from_bbox((-88.0, 32.0, -85.0, 34.5)), srid=4326)
KEY = "aprs_test-key-for-site-one"
STORE = {"history": "full", "measure_only": False, "retention_hours": 72}


def car(lat="3330.00N", lon="08645.00W", call="KD4SAM-9", comment="mobile"):
    return f"{call}>APDR16,WIDE1-1,qAR,W4GATE-10:!{lat}/{lon}>{comment}"


@pytest.fixture
def site():
    return Site.objects.create(
        name="one", key_hash=hash_key(KEY), key_prefix=KEY[:12], area=ALABAMA,
        config=dict(STORE),
    )  # fmt: skip


def processor(site):
    Monitor.get()
    return listen.Processor(listen.load_sites())


def flush(proc, now):
    listen.write(proc.take(now), now)


def test_measure_only_counts_but_stores_nothing(site):
    site.config = {**STORE, "measure_only": True}
    site.save()
    proc, now = processor(site), timezone.now()
    proc.feed(car(), now)
    proc.feed("K4ABC>APRS,qAR,W4X::K4NWS    :hello{1", now)  # no position, station unknown
    flush(proc, now)
    assert not Station.objects.exists()
    counts = {(c.packet_kind, c.station_kind, c.site_id): c for c in HourCount.objects.all()}
    assert counts[("position", "moving", site.pk)].packets == 1
    assert counts[("position", "moving", site.pk)].history_rows == 1  # what full would write
    assert counts[("message", "other", None)].packets == 1
    assert len(Recent.objects.get().lines) == 2


def test_history_only_when_moved_or_every_ten_minutes(site):
    proc, now = processor(site), timezone.now()
    partitions.ensure(now)
    proc.feed(car(comment="one"), now)
    proc.feed(car(comment="two"), now + timedelta(seconds=40))  # same place: latest only
    proc.feed(car(lat="3330.10N"), now + timedelta(seconds=80))  # ~185 m north: history
    proc.feed(car(lat="3330.10N", comment="x"), now + timedelta(minutes=12))  # 10 min passed
    flush(proc, now + timedelta(minutes=12))
    station = Station.objects.get(callsign="KD4SAM-9")
    assert station.kind == "moving" and station.comment == "x" and station.via_rf
    assert station.igate == "W4GATE-10" and station.device == "APRSdroid"
    assert Position.objects.filter(callsign="KD4SAM-9").count() == 3


def test_fixed_station_kept_latest_only_and_status(site):
    proc, now = processor(site), timezone.now()
    proc.feed("K4HOM>APRS,TCPIP*,qAC,T2:!3330.00N/08645.00W-QTH", now)
    proc.feed("K4HOM>APRS,TCPIP*,qAC,T2:>Monitoring 146.88", now + timedelta(seconds=10))
    flush(proc, now + timedelta(seconds=10))
    station = Station.objects.get(callsign="K4HOM")
    assert station.kind == "fixed" and station.status_text == "Monitoring 146.88"
    assert not Position.objects.filter(callsign="K4HOM").exists()


def test_duplicates_outside_and_killed_objects(site):
    proc, now = processor(site), timezone.now()
    line = car()
    proc.feed(line, now)
    proc.feed(line.replace("W4GATE-10", "W4OTHER"), now + timedelta(seconds=5))  # via 2nd iGate
    proc.feed(car(call="K4FAR", lat="4000.00N"), now)  # in the filter box, outside the area
    obj = "W4REP>APRS,qAC,T2:;NET-1    {}111111z3326.00N/08648.00Wr"
    proc.feed(obj.format("*"), now)
    flush(proc, now)
    assert set(Station.objects.values_list("callsign", flat=True)) == {"KD4SAM-9", "NET-1"}
    assert Station.objects.get(callsign="NET-1").owner == "W4REP"
    assert sum(HourCount.objects.values_list("packets", flat=True)) == 2
    proc.feed(obj.format("_"), now + timedelta(minutes=1))
    flush(proc, now + timedelta(minutes=1))
    assert not Station.objects.filter(callsign="NET-1").exists()


def test_housekeeping_retention_and_size_cap(site, monkeypatch):
    now = timezone.now()
    partitions.ensure(now - timedelta(hours=80), hours_ahead=0)
    partitions.ensure(now)
    Station.objects.create(
        callsign="OLD", location=ALABAMA.centroid, kind="fixed", packet_kind="position",
        first_heard=now - timedelta(hours=80), last_heard=now - timedelta(hours=80),
    )  # fmt: skip
    rules = listen.load_sites()
    assert not listen.housekeeping(rules, now)
    names = partitions.existing()
    assert partitions.name_for(partitions.hour_start(now - timedelta(hours=80))) not in names
    assert partitions.name_for(partitions.hour_start(now)) in names
    assert not Station.objects.filter(callsign="OLD").exists()

    monkeypatch.setattr(limits, "size_cap_bytes", lambda: 1)
    assert listen.housekeeping(rules, now)
    assert Monitor.get().capped_at is not None
    proc = listen.Processor(rules, capped=True)
    proc.feed(car(), now)
    flush(proc, now)
    assert Station.objects.filter(callsign="KD4SAM-9").exists()
    assert not Position.objects.exists()  # capped: last positions only


def test_filter_has_a_box_per_separate_area(site):
    Site.objects.create(
        name="two", key_hash=hash_key("aprs_two"), key_prefix="aprs_two",
        area=MultiPolygon(Polygon.from_bbox((-100.0, 35.0, -98.0, 36.0)), srid=4326),
        config=dict(STORE),
    )  # fmt: skip
    text = listen.build_filter(listen.load_sites())
    assert text.split() == ["a/34.50/-88.00/32.00/-85.00", "a/36.00/-100.00/35.00/-98.00"]
    assert listen.build_filter([]) == ""


# ------------------------------------------------------------------------------- API


def auth(key=KEY):
    return {"HTTP_AUTHORIZATION": f"Bearer {key}"}


def test_api_needs_a_site_key(client, site):
    assert client.get("/v1/status").status_code == 401
    assert client.get("/v1/status", **auth("aprs_wrong")).status_code == 401
    assert client.get("/healthz").status_code == 200


def test_config_is_checked_against_the_limits(client, site, monkeypatch):
    body = {
        "version": "abc", "history": "latest", "store": {"moving": "full"},
        "retention_hours": 500, "measure_only": False, "margin_km": 150,
        "area": json.loads(Polygon.from_bbox((-87.0, 33.0, -86.0, 34.0)).geojson),
    }  # fmt: skip
    response = client.put("/v1/config", json.dumps(body), "application/json", **auth())
    assert response.status_code == 200, response.content
    assert response.json()["retention_hours"] == 72  # never past the owner's limit
    site.refresh_from_db()
    assert site.config_version == "abc" and site.config["history"] == "latest"
    assert site.area.geom_type == "MultiPolygon"
    bad = client.put("/v1/config", json.dumps({**body, "store": {"x": "full"}}),
                     "application/json", **auth())  # fmt: skip
    assert bad.status_code == 400
    monkeypatch.setattr(limits, "max_area_km2", lambda: 10)
    big = client.put("/v1/config", json.dumps(body), "application/json", **auth())
    assert big.status_code == 400 and "larger" in big.json()["error"]


def test_stations_track_census_recent(client, site):
    proc, now = processor(site), timezone.now()
    partitions.ensure(now)
    proc.feed(car(), now)
    proc.feed(car(lat="3331.00N"), now + timedelta(seconds=30))
    other = Site.objects.create(
        name="two", key_hash=hash_key("aprs_two"), key_prefix="aprs_two",
        area=MultiPolygon(Polygon.from_bbox((-100.0, 35.0, -98.0, 36.0)), srid=4326),
    )  # fmt: skip
    flush(proc, now + timedelta(seconds=30))

    data = client.get("/v1/stations?bbox=-88,32,-85,35", **auth()).json()
    assert [s["callsign"] for s in data["stations"]] == ["KD4SAM-9"]
    assert data["stations"][0]["igate"] == "W4GATE-10"
    assert client.get("/v1/stations?bbox=-80,32,-79,33", **auth()).json()["stations"] == []
    assert client.get("/v1/stations", **auth("aprs_two")).json()["stations"] == []
    assert other.pk  # the other site sees nothing of this area

    track = client.get("/v1/station/KD4SAM-9", **auth()).json()["track"]
    assert len(track) == 2
    assert client.get("/v1/station/KD4SAM-9", **auth("aprs_two")).status_code == 404

    census = client.get("/v1/census", **auth()).json()
    assert census["rows"][0]["packets"] == 2 and census["rows"][0]["station_kind"] == "moving"
    assert len(client.get("/v1/recent", **auth()).json()["lines"]) == 2
    assert client.get("/v1/recent", **auth("aprs_two")).json()["lines"] == []
    status = client.get("/v1/status", **auth()).json()
    assert status["stations"] == 1 and status["limits"]["max_retention_hours"] == 72


def test_add_site_prints_a_working_key(client):
    out = io.StringIO()
    call_command("aprs_add_site", "example-site", stdout=out)
    key = out.getvalue().split("APRS_MONITOR_KEY=")[1].split()[0]
    assert Site.objects.get(name="example-site").key_hash == hash_key(key)
    assert client.get("/v1/status", **auth(key)).status_code == 200


def test_rates_count_from_the_first_packet(client, site):
    proc = processor(site)
    start = timezone.now() - timedelta(minutes=10)
    for i in range(60):  # 60 packets over the last 10 minutes
        proc.feed(car(lat=f"33{30 + i % 2}.00N", comment=str(i)), start + timedelta(seconds=10 * i))
    flush(proc, timezone.now())
    census = client.get("/v1/census", **auth()).json()
    assert 590 <= census["seconds"] <= 610  # not since the top of the hour
    status = client.get("/v1/status", **auth()).json()
    assert 0.09 <= status["site_packets_per_second"] <= 0.11


def test_station_table_storage():
    """Unlogged, room for in-place updates, and only the indexes it needs (DBA review)."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'aprsmon_station'")
        names = sorted(r[0] for r in cur.fetchall())
        cur.execute(
            "SELECT relpersistence, reloptions FROM pg_class WHERE relname = 'aprsmon_station'"
        )
        persistence, options = cur.fetchone()
    assert len(names) == 2 and names[0].startswith("aprsmon_station_location")
    assert names[1] == "aprsmon_station_pkey"
    assert persistence == "u" and "fillfactor=70" in options


def test_history_starts_when_measure_only_is_turned_off(site):
    """Measure only simulates history for the estimate; real rows start right away after."""
    site.config = {**STORE, "measure_only": True}
    site.save()
    proc, now = processor(site), timezone.now()
    partitions.ensure(now)
    proc.feed(car(), now)
    site.config = dict(STORE)
    site.save()
    proc.rules = listen.load_sites()
    proc.feed(car(comment="later"), now + timedelta(minutes=1))  # same place, 1 min on
    flush(proc, now + timedelta(minutes=1))
    assert Position.objects.filter(callsign="KD4SAM-9").count() == 1


def test_in_stack_key_needs_no_setup(client):
    """In the stack the app and aprs-migrate derive the same key from DJANGO_SECRET_KEY."""
    from apps.aprsmon import keys
    from apps.aprsmon.management.commands.aprs_prepare import ensure_local_site

    assert keys.in_stack("aprs") and keys.in_stack("x, aprs") and not keys.in_stack("aprsx")
    assert not ensure_local_site("")  # a monitor on its own server: nothing registered
    assert ensure_local_site("first-secret")
    assert client.get("/v1/status", **auth(keys.local_key("first-secret"))).status_code == 200
    ensure_local_site("rotated-secret")  # the next deploy after the secret key changed
    assert Site.objects.filter(name=keys.LOCAL_SITE).count() == 1
    assert client.get("/v1/status", **auth(keys.local_key("first-secret"))).status_code == 401
    assert client.get("/v1/status", **auth(keys.local_key("rotated-secret"))).status_code == 200
    assert keys.local_key("x") == keys.local_key("x") and "x" not in keys.local_key("x")[5:]


def test_history_heard_last_hour_is_kept(site):
    """A row heard before the hour, written after it: its partition is created too."""
    proc = processor(site)
    now = timezone.now()
    proc.feed(car(), now - timedelta(hours=1, minutes=1))
    flush(proc, now)
    assert Position.objects.filter(callsign="KD4SAM-9").count() == 1


def test_idle_check_interval_is_tuneable(client, site, monkeypatch):
    """Config → APRS sets how often an idle monitor looks for settings; the shortest any
    site asks for wins, within 5-300 s; APRS_IDLE_SECONDS when none has asked."""
    Site.objects.all().update(config={})
    monkeypatch.delenv("APRS_IDLE_SECONDS", raising=False)
    assert listen.idle_seconds() == 10
    monkeypatch.setenv("APRS_IDLE_SECONDS", "45")
    assert listen.idle_seconds() == 45
    body = {"version": "v", "idle_seconds": 2, "measure_only": True}
    response = client.put("/v1/config", json.dumps(body), "application/json", **auth())
    assert response.status_code == 200
    site.refresh_from_db()
    assert site.config["idle_seconds"] == 5  # clamped
    Site.objects.create(name="two", key_hash=hash_key("aprs_two"), key_prefix="aprs_two",
                        config={"idle_seconds": 30})  # fmt: skip
    assert listen.idle_seconds() == 5


def test_nul_characters_are_dropped_before_writing(site):
    """A packet with a NUL in it once failed every write, so the listener kept reconnecting."""
    proc, now = processor(site), timezone.now()
    proc.feed(car(comment="bad\x00comment"), now)
    proc.feed("K4ABC>APRS,qAR,W4X:>status\x00text", now)
    flush(proc, now)  # no error
    assert Station.objects.get(callsign="KD4SAM-9").comment == "badcomment"
    assert all("\x00" not in line for line, _ in Recent.objects.get().lines)


def test_server_keepalive_lines_are_not_kept_as_notes():
    from apps.aprsmon.listen import _keepalive

    assert _keepalive("# aprsc 2.1.19-g730c5c0 17 Dec 2026 00:51:49 GMT T2USANE 1.2.3.4:14580")
    assert _keepalive("# javAPRSSrvr 4.3.1b05")
    assert not _keepalive("# Port full.")
    assert not _keepalive("# logresp N0CALL unverified, server T2USANE")
