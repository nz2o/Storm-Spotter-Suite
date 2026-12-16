"""Possible power-outage and coverage signs (FR-179): what the listener learns, each signal,
the feed guard, the monitor's API and the app's layer, Slack post and Status."""

import json
from datetime import UTC, datetime, timedelta

import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon

from apps.aprs import config, power, sync
from apps.aprsmon import listen
from apps.aprsmon import power as mpower
from apps.aprsmon.keys import hash_key
from apps.aprsmon.models import Monitor, Signal, Site, Station
from apps.core import status

pytestmark = pytest.mark.django_db
MON = "http://aprs-api:8000"
ALABAMA = MultiPolygon(Polygon.from_bbox((-88.0, 32.0, -85.0, 34.5)), srid=4326)
KEY = "aprs_test-key-for-site-one"
T0 = datetime(2026, 12, 16, 1, 0, tzinfo=UTC)
HOUSES = {"K4HA": ("3330.00N", "08645.00W"), "K4HB": ("3331.00N", "08646.00W"),
          "K4HC": ("3330.50N", "08644.00W")}  # within a few km of each other  # fmt: skip
FAR = {f"K4F{c}": ("3410.00N", f"0860{i}.00W") for i, c in enumerate("ABCDEF")}


@pytest.fixture
def site():
    return Site.objects.create(
        name="one", key_hash=hash_key(KEY), key_prefix=KEY[:12], area=ALABAMA,
        config={"history": "full", "measure_only": False, "retention_hours": 72},
    )  # fmt: skip


def house(call, where, comment="QTH"):
    return f"{call}>APRS,TCPIP*,qAC,T2:!{where[0]}/{where[1]}-{comment}"


def proc_for(site):
    Monitor.get()
    return listen.Processor(listen.load_sites())


def beacon_all(proc, stations, start, minutes, every=10):
    for m in range(0, minutes, every):
        for call, where in stations.items():
            proc.feed(house(call, where, f"QTH {m}"), start + timedelta(minutes=m))


def signals(proc, now):
    by_site, _ = proc.signals(now)
    return next(iter(by_site.values()))


def test_learns_the_usual_interval(site):
    proc = proc_for(site)
    beacon_all(proc, HOUSES, T0, 60)
    assert proc.cache["K4HA"].learned.interval() == 600
    _, updates = proc.signals(T0 + timedelta(minutes=60))
    assert (600, None, None, "K4HA") in updates


def test_cluster_gone_silent_is_a_possible_outage(site):
    proc = proc_for(site)
    beacon_all(proc, {**HOUSES, **FAR}, T0, 60)
    beacon_all(proc, FAR, T0 + timedelta(minutes=60), 70)
    found = signals(proc, T0 + timedelta(minutes=125))
    kinds = sorted(s["kind"] for s in found)
    assert kinds == ["outage", "silent", "silent", "silent"]
    outage = next(s for s in found if s["kind"] == "outage")
    assert outage["detail"]["silent"] == ["K4HA", "K4HB", "K4HC"]
    assert outage["detail"]["heard_pct"] == 0 and outage["area"].geom_type == "Polygon"
    assert outage["since"] == T0 + timedelta(minutes=50)


def test_a_single_silent_station_is_not_an_outage(site):
    proc = proc_for(site)
    beacon_all(proc, {**HOUSES, **FAR}, T0, 60)
    beacon_all(proc, {**FAR, "K4HA": HOUSES["K4HA"], "K4HB": HOUSES["K4HB"]},
               T0 + timedelta(minutes=60), 70)  # fmt: skip
    found = signals(proc, T0 + timedelta(minutes=125))
    assert [(s["kind"], s["callsign"]) for s in found] == [("silent", "K4HC")]


def test_silence_everywhere_is_our_feed_not_an_outage(site):
    proc = proc_for(site)
    beacon_all(proc, {**HOUSES, **FAR}, T0, 60)
    found = signals(proc, T0 + timedelta(minutes=125))  # nothing heard for over an hour
    assert [s["kind"] for s in found] == ["feed_problem"]


def test_igate_gone_silent_loses_coverage(site):
    proc = proc_for(site)
    gate = "W4GATE-10>APRS,TCPIP*,qAC,T2:!3330.00NI08645.00W&iGate"
    for m in range(0, 60, 10):
        proc.feed(gate.replace("iGate", f"iGate {m}"), T0 + timedelta(minutes=m))
        for i in range(3):
            proc.feed(f"K4RF{i}-9>APRS,WIDE1-1,qAR,W4GATE-10:!333{i}.00N/08640.00W>car {m}",
                      T0 + timedelta(minutes=m, seconds=5))  # fmt: skip
        beacon_all(proc, FAR, T0 + timedelta(minutes=m), 1)
    beacon_all(proc, FAR, T0 + timedelta(minutes=60), 70)
    found = {s["kind"]: s for s in signals(proc, T0 + timedelta(minutes=125))}
    assert found["igate_silent"]["callsign"] == "W4GATE-10"
    assert found["igate_silent"]["detail"]["rf_stations"] == 3


def test_low_voltage_from_telemetry_and_on_battery(site):
    proc = proc_for(site)
    digi = "K4DIG>APRS,qAR,W4X:!3330.00N/08645.00W#digi"
    proc.feed(digi, T0)
    proc.feed("K4DIG>APRS,qAR,W4X::K4DIG    :PARM.Battery,Temp,,,,AC", T0)
    proc.feed("K4DIG>APRS,qAR,W4X::K4DIG    :UNIT.Volts", T0)
    proc.feed("K4DIG>APRS,qAR,W4X::K4DIG    :EQNS.0,0.1,0,0,1,0,0,1,0,0,1,0,0,1,0", T0)
    proc.feed("K4DIG>APRS,qAR,W4X::K4DIG    :BITS.11111111,Digi", T0)
    for i in range(8):  # 13.8 V every 10 minutes, AC on
        proc.feed(f"K4DIG>APRS,qAR,W4X:T#{i:03d},138,0,0,0,0,10000000",
                  T0 + timedelta(minutes=10 * (i + 1)))  # fmt: skip
    now = T0 + timedelta(minutes=95)
    proc.feed("K4DIG>APRS,qAR,W4X:T#099,126,0,0,0,0,00000000", now)  # 12.6 V, AC off
    found = {s["kind"]: s for s in signals(proc, now)}
    assert found["low_voltage"]["detail"]["voltage"] == 12.6
    assert found["low_voltage"]["detail"]["normal"] == 13.8
    assert found["on_battery"]["detail"]["said"] == "AC off"
    _, updates = proc.signals(now)
    assert any(u[3] == "K4DIG" and u[1] == 12.6 and u[2] == 13.8 for u in updates)


def test_voltage_and_battery_keywords_in_comments(site):
    learned = mpower.Learned()
    from apps.aprsmon.parse import parse

    p = parse("K4X>APRS,qAR,W4X:!3330.00N/08645.00W-Home 12.9V ON BATTERY")
    mpower.observe(learned, p, T0, None, None, ["ON BATTERY"])
    assert learned.voltage == 12.9 and learned.on_battery == "ON BATTERY"
    p = parse("K4X>APRS,qAR,W4X:>Vbat=13.7 all good")
    mpower.observe(learned, p, T0 + timedelta(minutes=20), None, None, ["ON BATTERY"])
    assert learned.voltage == 13.7 and learned.on_battery == ""


def test_signals_written_and_served(client, site, settings):
    proc = proc_for(site)
    beacon_all(proc, {**HOUSES, **FAR}, T0, 60)
    beacon_all(proc, FAR, T0 + timedelta(minutes=60), 70)
    for call in list(HOUSES) + list(FAR):
        Station.objects.create(callsign=call, location="POINT(-86.75 33.5)", kind="fixed",
                               packet_kind="position", first_heard=T0, last_heard=T0)  # fmt: skip
    by_site, updates = proc.signals(T0 + timedelta(minutes=125))
    mpower.write(by_site, updates)
    assert Signal.objects.filter(kind="outage").count() == 1
    assert Station.objects.get(callsign="K4HA").beacon_interval_s == 600
    mpower.write(by_site, updates)  # rewritten, not added to
    assert Signal.objects.filter(kind="silent").count() == 3
    settings.ROOT_URLCONF = "spotter.urls_aprs"
    got = client.get("/v1/power", HTTP_AUTHORIZATION=f"Bearer {KEY}").json()["signals"]
    outage = next(s for s in got if s["kind"] == "outage")
    assert outage["area"]["type"] == "Polygon" and outage["detail"]["silent"][0] == "K4HA"


def test_site_power_settings_are_cleaned():
    cfg = mpower.settings({"power": {"signals": ["outage", "bogus"], "voltage_drop": 99,
                                     "min_cluster": "x", "keywords": ["on gen "]}})  # fmt: skip
    assert cfg["signals"] == ["outage"] and cfg["voltage_drop"] == 5.0
    assert cfg["min_cluster"] == 3 and cfg["keywords"] == ["ON GEN"]


# --- the app ---------------------------------------------------------------------------------


@pytest.fixture
def monitor(settings):
    settings.APRS_MONITOR_URL = MON
    settings.APRS_MONITOR_KEY = "aprs_site-key"
    config.save({"enabled": True, "who_shows": "all",
                 "power": {"slack_channel": "C0POWER", "signals": ["outage", "igate_silent",
                                                                   "silent"]}})  # fmt: skip
    import redis

    r = redis.Redis.from_url(settings.REDIS_URL)
    for key in [*r.scan_iter("sss:aprs:*"), *r.scan_iter("sss:cache:map:aprs*")]:
        r.delete(key)
    return settings


OUTAGE = {"kind": "outage", "callsign": "", "lat": 33.5, "lon": -86.75,
          "area": {"type": "Polygon", "coordinates": [[[-86.8, 33.4], [-86.7, 33.4],
                                                       [-86.7, 33.6], [-86.8, 33.4]]]},
          "since": "2026-12-16T01:50:00+00:00",
          "detail": {"silent": ["K4HA", "K4HB", "K4HC"], "usual": 3, "heard": 0,
                     "heard_pct": 0}}  # fmt: skip


class FakeBot:
    def __init__(self):
        self.sent = []

    def post(self, channel, text, blocks):
        self.sent.append((channel, text))


@respx.mock
def test_slack_post_once_and_status(monitor, monkeypatch):
    from apps.aprs import messages

    bot = FakeBot()
    monkeypatch.setattr(messages, "_bot", lambda: bot)
    gate = {"kind": "igate_silent", "callsign": "W4GATE-10", "lat": 33.5, "lon": -86.75,
            "detail": {"rf_stations": 3}}  # fmt: skip
    route = respx.get(f"{MON}/v1/power").respond(json={"signals": [OUTAGE, gate]})
    assert power.check() == 2
    assert [c for c, _ in bot.sent] == ["C0POWER", "C0POWER"]
    assert "Possible power outage" in bot.sent[0][1] and "not confirmed" in bot.sent[0][1]
    assert power.check(force=True) == 0  # already posted
    assert power.check() == 0 and route.call_count == 2  # at most every 2 minutes
    assert status.feeds()["aprs_coverage"]["ok"]
    route.respond(json={"signals": [{"kind": "feed_problem", "detail": {"usual": 20,
                                                                        "heard": 3}}]})  # fmt: skip
    power.check(force=True)
    feed = status.feeds()["aprs_coverage"]
    assert not feed["ok"] and "3 of 20" in feed["detail"]


@respx.mock
def test_power_map_layer_and_config(client, monitor):
    respx.get(f"{MON}/v1/power").respond(json={"signals": [OUTAGE]})
    assert client.get("/map/aprs-power/").json()["signals"][0]["kind"] == "outage"
    page = client.get("/").content.decode()
    assert "aprsPowerUrl" in page
    config.save({"enabled": False})
    assert client.get("/map/aprs-power/").json() == {"off": True}


def test_sync_sends_power_settings(monitor):
    config.save({"power": {"keywords": "on gen, ac fail", "always_watch": "k4nws-10 bad!",
                           "min_cluster": 4, "signals": ["outage"]}})  # fmt: skip
    body = sync.body()["power"]
    assert body["keywords"] == ["ON GEN", "AC FAIL"] and body["always_watch"] == ["K4NWS-10"]
    assert body["min_cluster"] == 4 and body["signals"] == ["outage"]
    assert json.dumps(body)


@pytest.mark.urls("spotter.urls_admin")
def test_config_power_section(admin_client, monitor):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{MON}/v1/census").respond(json={"rows": []})
        mock.put(f"{MON}/v1/config").respond(json={"applied_version": "x", "limits": {}})
        mock.get(f"{MON}/v1/status").respond(json={"connected": True})
        assert "Power and coverage" in admin_client.get("/config/aprs/").content.decode()
        admin_client.post("/config/aprs/save/", {
            "enabled": "on", "history": "full", "power_signals": ["outage", "low_voltage"],
            "power_voltage_drop": "0.8", "power_min_cluster": "5",
            "power_silence_multiple": "4", "power_keywords": "on gen",
            "power_layer_default_on": "on", "power_slack_channel": "#power",
        })  # fmt: skip
    p = config.get()["power"]
    assert p["signals"] == ["low_voltage", "outage"] or set(p["signals"]) == {
        "outage",
        "low_voltage",
    }
    assert p["voltage_drop"] == 0.8 and p["min_cluster"] == 5 and p["layer_default_on"]
    assert p["slack_channel"] == "#power" and p["keywords"] == "ON GEN"
