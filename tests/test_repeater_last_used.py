"""Repeaters' last used (FR-62; owner decision 2026-12-20): the newest of an on-air net
check-in and an APRS station nearby beaconing the repeater's frequency."""

from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.utils import timezone

from apps.aprs import config
from apps.aprsmon import listen
from apps.aprsmon.keys import hash_key
from apps.aprsmon.models import Monitor, Site, Station
from apps.core import mapdata
from apps.nets import lastused, service
from apps.nets.models import Repeater

from .test_aprs_live import ALABAMA, KEY, MON
from .test_nets import no_geocode, office, person, start  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
SHELBY = Point(-86.8, 33.5, srid=4326)


@pytest.fixture
def monitor(settings):
    settings.APRS_MONITOR_URL = MON
    settings.APRS_MONITOR_KEY = "aprs_site-key"
    config.save({"enabled": True})
    return settings


def repeater(freq="146.9400", **kw):
    return Repeater.objects.create(
        callsign="W4SHL", frequency_mhz=Decimal(freq), location=SHELBY, **kw
    )


def beacon(call="KD4SAM-9", freq="146.940", minutes_ago=0, lat=33.6, lon=-86.7, tone=""):
    at = timezone.now() - timedelta(minutes=minutes_ago)
    return {"callsign": call, "lat": lat, "lon": lon, "kind": "moving", "freq": freq,
            "tone": tone, "via_rf": True, "freq_at": at.isoformat()}  # fmt: skip


# --- the monitor ------------------------------------------------------------------------------


@pytest.fixture
def site():
    return Site.objects.create(
        name="one", key_hash=hash_key(KEY), key_prefix=KEY[:12], area=ALABAMA,
        config={"history": "latest", "measure_only": False, "retention_hours": 72},
    )  # fmt: skip


def test_monitor_remembers_when_a_frequency_was_beaconed(site):
    Monitor.get()
    proc, then = listen.Processor(listen.load_sites()), timezone.now() - timedelta(minutes=5)
    proc.feed("KD4SAM-9>APK004,WIDE1-1,qAR,W4X:=3330.00N/08645.00W>146.940MHz T100 -060", then)
    listen.write(proc.take(then), then)
    now = timezone.now()
    proc.feed("KD4SAM-9>APK004,WIDE1-1,qAR,W4X:=3331.00N/08645.00W>on my way", now)
    listen.write(proc.take(now), now)
    s = Station.objects.get()
    assert (s.freq, s.tone, s.offset_khz) == ("146.940", "T100", -600)  # kept from before
    assert abs((s.freq_at - then).total_seconds()) < 1 and s.last_heard > s.freq_at


@pytest.mark.urls("spotter.urls_aprs")
def test_monitor_api_voice(client, site):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {KEY}"}
    now = timezone.now()
    base = {"location": "POINT(-86.8 33.5)", "kind": "moving", "packet_kind": "position",
            "first_heard": now, "last_heard": now, "freq": "146.940", "freq_at": now}  # fmt: skip
    Station.objects.create(callsign="KD4SAM-9", **base)
    Station.objects.create(callsign="K4HOME", **{**base, "kind": "fixed"})
    Station.objects.create(callsign="W4RPT", **{**base, "kind": "object", "owner": "W4X"})
    Station.objects.create(callsign="K4OLD-9", **{**base, "freq_at": now - timedelta(days=2)})
    Station.objects.create(callsign="K4NONE-9", **{**base, "freq": "", "freq_at": None})
    got = client.get("/v1/voice", **auth).json()["stations"]
    assert sorted(s["callsign"] for s in got) == ["K4HOME", "KD4SAM-9"]
    got = client.get("/v1/voice?kinds=moving", **auth).json()["stations"]
    assert [s["callsign"] for s in got] == ["KD4SAM-9"] and got[0]["freq"] == "146.940"
    assert client.get("/v1/voice").status_code == 401


# --- matching ---------------------------------------------------------------------------------


def test_tones():
    pl = Repeater(tone_type="ctcss", tone="88.5")
    assert lastused.tone_matches(pl, "T088") and lastused.tone_matches(pl, "C088")
    assert not lastused.tone_matches(pl, "T100") and not lastused.tone_matches(pl, "D023")
    assert lastused.tone_matches(pl, "") and lastused.tone_matches(pl, "off")
    dcs = Repeater(tone_type="dcs", tone="023")
    assert lastused.tone_matches(dcs, "D023") and not lastused.tone_matches(dcs, "T100")
    assert lastused.tone_matches(Repeater(tone_type="none"), "T100")


def test_aprs_use_needs_the_frequency_nearby_and_the_tone():
    r = repeater(tone_type="ctcss", tone="100.0")
    newest = beacon("K4NEW-9", minutes_ago=1, tone="T100")
    rows = [
        beacon("K4OLD-9", minutes_ago=30),
        newest,
        beacon("K4FAR-9", lat=36.0, lon=-90.0),  # 146.94 elsewhere
        beacon("K4TONE-9", tone="T123"),  # another repeater on 146.94
        beacon("K4OTHER-9", freq="146.880"),
        beacon("K4FOUR-9", freq="146.9405", minutes_ago=0.5),  # 4 decimals: still it
    ]
    at, via, who = lastused.aprs_use(r, rows, 80)
    assert (via, who) == ("aprs", "K4FOUR-9")
    assert lastused.aprs_use(r, rows[:2], 80)[2] == "K4NEW-9"
    nowhere = Repeater(callsign="W4X", frequency_mhz=Decimal("146.94"), tone_type="none")
    assert lastused.aprs_use(nowhere, [rows[2]], 80)[2] == "K4FAR-9"  # no location: anywhere


# --- update -----------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def first_run():
    cache.delete(lastused.POLLED_KEY)


def test_check_ins_record_it_at_once_online_ones_dont(office):  # noqa: F811
    r, other = repeater(), repeater("147.1200")
    ncs = person("ncs", "K4NCS", role=True)
    pat = person("pat", "KD4PAT")
    net = start(ncs, office, repeaters=[r])
    service.self_check_in(net, pat)
    r.refresh_from_db()
    assert r.last_used_at is None  # by the net's link: nobody keyed up
    service.check_in(net, ncs, "KD4PAT")  # then heard on the air
    r.refresh_from_db()
    assert (r.last_used_via, r.last_used_by) == ("net", "KD4PAT") and r.last_used_at
    other.refresh_from_db()
    assert other.last_used_at is None

    service.off_frequency(net, ncs, "147.12", station_id=net.stations.get().pk)
    other.refresh_from_db()
    assert (other.last_used_via, other.last_used_by) == ("net", "KD4PAT")

    later = timezone.now() + timedelta(hours=1)
    lastused.record([r], later, "aprs", "KD4SAM-9")
    assert lastused.record([r], later - timedelta(minutes=5), "net", "N4XYZ") == 0  # older
    r.refresh_from_db()
    assert (r.last_used_at, r.last_used_by) == (later, "KD4SAM-9")


@respx.mock
def test_aprs_job_asks_only_since_its_last_run(monitor):
    r = repeater()
    route = respx.get(f"{MON}/v1/voice").mock(
        return_value=httpx.Response(200, json={"stations": [beacon(minutes_ago=10)]})
    )
    assert lastused.update() == 1
    assert route.calls.last.request.url.params["since"] == str(24 * 60 + 1)  # the first run
    assert route.calls.last.request.url.params["kinds"] == "moving"
    r.refresh_from_db()
    assert (r.last_used_via, r.last_used_by) == ("aprs", "KD4SAM-9")
    stamp = r.last_used_at

    assert lastused.update() == 0  # the same beacon again: no change
    assert int(route.calls.last.request.url.params["since"]) <= 4  # since the last run
    route.mock(return_value=httpx.Response(200, json={"stations": []}))  # aged out: kept
    lastused.update()
    r.refresh_from_db()
    assert r.last_used_at == stamp

    cache.set(lastused.POLLED_KEY, timezone.now() - timedelta(hours=1))
    route.mock(side_effect=httpx.ConnectError("down"))
    assert lastused.update() == 0
    route.mock(return_value=httpx.Response(200, json={"stations": []}))
    lastused.update()  # asks from the last good run, not from the failed one
    assert int(route.calls.last.request.url.params["since"]) >= 60


def test_aprs_off_or_unset_asks_nothing(settings):
    since = timezone.now()
    settings.APRS_MONITOR_URL = ""
    assert lastused.voice_stations(config.get(), since) is None
    settings.APRS_MONITOR_URL, settings.APRS_MONITOR_KEY = MON, "k"
    config.save({"enabled": True, "repeater_use": False})
    assert lastused.voice_stations(config.get(), since) is None
    assert lastused.update() == 0


def test_all_kinds_setting(monitor):
    config.save({"repeater_kinds": "all", "repeater_km": 999})
    cfg = config.get()
    assert cfg["repeater_km"] == 300
    with respx.mock:
        route = respx.get(f"{MON}/v1/voice").mock(
            return_value=httpx.Response(200, json={"stations": []})
        )
        lastused.voice_stations(cfg, timezone.now())
    assert route.calls.last.request.url.params["kinds"] == "moving,fixed,other"


def test_shown_on_the_map_without_who():
    r = repeater()
    Repeater.objects.filter(pk=r.pk).update(
        last_used_at=timezone.now(), last_used_via="aprs", last_used_by="KD4SAM-9"
    )
    props = mapdata.repeater_features()[0]["properties"]
    assert props["last_used"] and props["last_used_via"] == "APRS"
    assert "KD4SAM" not in str(props)
