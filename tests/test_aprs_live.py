"""APRS as live location (FR-174): followed callsigns on the monitor, the app's poll, and
recording into the person's live dot and history."""

import json
from datetime import timedelta

import httpx
import pytest
import respx
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone

from apps.accounts import presence
from apps.accounts.models import LocationFix, User, UserPresence
from apps.aprs import config, live, sync
from apps.aprsmon import follow, listen
from apps.aprsmon.keys import hash_key
from apps.aprsmon.models import Monitor, Site, Station

from .test_nets import person

pytestmark = pytest.mark.django_db
MON = "http://aprs-api:8000"
ALABAMA = MultiPolygon(Polygon.from_bbox((-88.0, 32.0, -85.0, 34.5)), srid=4326)
KEY = "aprs_test-key-for-site-one"


@pytest.fixture
def monitor(settings):
    settings.APRS_MONITOR_URL = MON
    settings.APRS_MONITOR_KEY = "aprs_site-key"
    config.save({"enabled": True})
    return settings


def follower(name="sam", call="KD4SAM", ssids=""):
    user = person(name, call)
    User.objects.filter(pk=user.pk).update(approval_status=User.Approval.APPROVED)
    UserPresence.objects.create(user=user, aprs_live=True, aprs_ssids=ssids)
    return User.objects.get(pk=user.pk)


def heard(call, minutes_ago=0, via_rf=True, ambiguity=0, lat=33.5, lon=-86.8):
    at = timezone.now() - timedelta(minutes=minutes_ago)
    return {"callsign": call, "lat": lat, "lon": lon, "via_rf": via_rf,
            "ambiguity": ambiguity, "last_heard": at.isoformat()}  # fmt: skip


# --- follow patterns --------------------------------------------------------------------------


def test_follow_patterns():
    assert follow.clean(["nz2o-9", "NZ2O-0", "NZ2O-*", "NZ2O-16", "x", "K4/AB"]) == [
        "NZ2O", "NZ2O-*", "NZ2O-9",
    ]  # fmt: skip
    assert follow.clean("NZ2O") is None
    m = follow.Matcher(["NZ2O-9", "K4ABC", "W4XYZ-*"])
    assert m.matches("nz2o-9") and not m.matches("NZ2O-7") and not m.matches("NZ2O")
    assert m.matches("K4ABC") and m.matches("K4ABC-0") and not m.matches("K4ABC-1")
    assert m.matches("W4XYZ") and m.matches("W4XYZ-12")


# --- the monitor -------------------------------------------------------------------------------


@pytest.fixture
def site():
    return Site.objects.create(
        name="one", key_hash=hash_key(KEY), key_prefix=KEY[:12], area=ALABAMA,
        config={"history": "full", "measure_only": True, "retention_hours": 72,
                "follow": ["KD4SAM-9"]},
    )  # fmt: skip


def test_followed_stations_are_kept_even_in_measure_only(site):
    Monitor.get()
    proc, now = listen.Processor(listen.load_sites()), timezone.now()
    proc.feed("KD4SAM-9>APDR16,WIDE1-1,qAR,W4GATE-10:!3330.00N/08645.00W>car", now)
    proc.feed("KD4SAM-7>APDR16,WIDE1-1,qAR,W4GATE-10:!3331.00N/08645.00W>ht", now)
    proc.feed("KD4SAM-9>APDR16,qAR,W4X:!4000.00N/08000.00W>away", now)  # outside the area
    listen.write(proc.take(now), now)
    assert list(Station.objects.values_list("callsign", "comment")) == [("KD4SAM-9", "car")]


@pytest.mark.urls("spotter.urls_aprs")
def test_monitor_api_follow_list_and_positions(client, site):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {KEY}"}
    body = {"version": "v2", "history": "full", "measure_only": True, "follow": ["kd4sam-*"],
            "area": json.loads(ALABAMA.geojson)}  # fmt: skip
    r = client.put("/v1/config", json.dumps(body), "application/json", **auth)
    assert r.status_code == 200, r.content
    site.refresh_from_db()
    assert site.config["follow"] == ["KD4SAM-*"]
    bad = client.put("/v1/config", json.dumps({**body, "follow": "KD4SAM"}),
                     "application/json", **auth)  # fmt: skip
    assert bad.status_code == 400
    now = timezone.now()
    base = {"location": "POINT(-86.8 33.5)", "kind": "moving", "packet_kind": "position",
            "first_heard": now, "last_heard": now}  # fmt: skip
    Station.objects.create(callsign="KD4SAM-9", **base)
    Station.objects.create(callsign="KD4SAM", **base)
    Station.objects.create(callsign="KD4SAMX-9", **base)  # a different callsign
    Station.objects.create(callsign="KD4SAM-5", owner="K4ABC", **base)  # an object's name
    Station.objects.create(callsign="KD4SAM-3", **{**base, "last_heard": now - timedelta(hours=2)})
    Station.objects.create(callsign="K4ABC-9", **base)
    got = client.get("/v1/followed", **auth).json()["stations"]
    assert [s["callsign"] for s in got] == ["KD4SAM", "KD4SAM-9"]
    assert client.get("/v1/followed").status_code == 401


# --- the app ------------------------------------------------------------------------------------


def test_ssids_and_followed_calls():
    assert presence.clean_ssids("9, -7 0 9") == "0,7,9"
    assert presence.clean_ssids("") == ""
    with pytest.raises(presence.PresenceError):
        presence.clean_ssids("16")
    sam = follower(ssids="0,9")
    assert presence.aprs_calls(sam, sam.presence) == ["KD4SAM", "KD4SAM-9"]
    sam.presence.aprs_ssids = ""
    assert presence.aprs_calls(sam, sam.presence) == ["KD4SAM-*"]
    sam.presence.aprs_live = False
    assert presence.aprs_calls(sam, sam.presence) == []


def test_sync_sends_the_follow_list(monitor):
    follower()
    off = follower("pat", "KD4PAT")
    User.objects.filter(pk=off.pk).update(is_active=False)  # suspended or deactivated
    follower("lee", "KD4LEE", ssids="9")
    assert sync.body()["follow"] == ["KD4LEE-9", "KD4SAM-*"]
    config.save({"enabled": False})
    assert sync.body()["follow"] == []


def test_record_aprs_into_live_dot_and_history():
    sam = follower()
    now = timezone.now()
    assert presence.record_aprs(sam, 33.5, -86.8, now - timedelta(minutes=3), now=now)
    p = UserPresence.objects.get(user=sam)
    assert p.status == "mobile" and p.source == "aprs" and not p.tracking  # Offline → Mobile
    fix = LocationFix.objects.get(user=sam)
    assert fix.source == "aprs" and fix.at == now - timedelta(minutes=3)
    dot = presence.live(p, now)
    assert dot["source"] == "aprs" and dot["colour"] == "green"
    # The same or an older position, or one under a minute later: not again.
    assert not presence.record_aprs(sam, 33.5, -86.8, now - timedelta(minutes=3), now=now)
    assert not presence.record_aprs(sam, 33.6, -86.8, now - timedelta(minutes=2.5), now=now)
    assert presence.record_aprs(sam, 33.6, -86.8, now - timedelta(minutes=1), now=now)
    # A position from their device in the last 2 minutes wins over APRS.
    presence.update(sam, tracking=True)
    presence.update(sam, lat=33.7, lon=-86.8, now=now)
    assert not presence.record_aprs(sam, 33.8, -86.8, now + timedelta(minutes=1), now=now)
    assert presence.record_aprs(sam, 33.8, -86.8, now + timedelta(minutes=3),
                                now=now + timedelta(minutes=3))  # fmt: skip
    # Home keeps them at the saved place; turned off, nothing is recorded.
    presence.update(sam, status="home")
    assert not presence.record_aprs(sam, 33.9, -86.8, now + timedelta(minutes=9),
                                    now=now + timedelta(minutes=9))  # fmt: skip
    presence.update(sam, status="mobile")
    UserPresence.objects.filter(user=sam).update(aprs_live=False)
    assert not presence.record_aprs(sam, 33.9, -86.8, now + timedelta(minutes=9),
                                    now=now + timedelta(minutes=9))  # fmt: skip


def test_record_only_during_nets_applies_to_aprs():
    presence.save_config(record_mode="net")
    sam = follower()
    assert not presence.record_aprs(sam, 33.5, -86.8, timezone.now())


def test_pick_prefers_rf():
    internet = heard("KD4SAM-7", 0, via_rf=False)
    rf = heard("KD4SAM-9", 1)
    old_rf = heard("KD4SAM-9", 5)
    assert live.pick([internet, rf]) is rf  # RF up to 2 minutes older wins
    assert live.pick([internet, old_rf]) is internet
    assert live.pick([internet, old_rf], rf_only=True) is old_rf
    assert live.pick([internet], rf_only=True) is None
    assert live.pick([heard("KD4SAM-9", ambiguity=3)]) is None  # too vague to use
    assert live.pick([heard("KD4SAM-9", ambiguity=1)])["ambiguity"] == 1


@respx.mock
def test_poll_records_each_persons_newest_position(monitor):
    sam = follower(ssids="9")
    lee = follower("lee", "KD4LEE")
    route = respx.get(f"{MON}/v1/followed").mock(return_value=httpx.Response(200, json={
        "stations": [heard("KD4SAM-9", 1, lat=33.1), heard("KD4SAM-7", 0, lat=33.2),
                     heard("KD4LEE-12", 2, ambiguity=2, lat=33.3)],
    }))  # fmt: skip
    assert live.poll() == 2
    assert route.calls[0].request.url.params["since"] == "15"
    assert UserPresence.objects.get(user=sam).location.y == pytest.approx(33.1)  # -7 not chosen
    lee_p = UserPresence.objects.get(user=lee)
    assert lee_p.location.y == pytest.approx(33.3) and lee_p.accuracy_m == 1852
    assert live.poll() == 0  # nothing newer
    respx.get(f"{MON}/v1/followed").mock(side_effect=httpx.ConnectError("down"))
    assert live.poll() == 0


def test_poll_does_nothing_when_off(settings):
    follower()
    assert live.poll() == 0


def test_profile_setting_and_sync(client, monitor, django_capture_on_commit_callbacks,
                                  monkeypatch):  # fmt: skip
    from apps.aprs import tasks

    sent = []
    monkeypatch.setattr(tasks.sync_monitor, "delay", lambda: sent.append(1))
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    page = client.get("/accounts/profile/").content.decode()
    assert "Use my APRS position as my live location" in page
    with django_capture_on_commit_callbacks(execute=True):
        client.post("/accounts/tracking/", {"aprs_form": "1", "aprs_live": "on",
                                            "aprs_ssids": "9 7"})  # fmt: skip
    p = UserPresence.objects.get(user=sam)
    assert p.aprs_live and p.aprs_ssids == "7,9" and sent == [1]
    with django_capture_on_commit_callbacks(execute=True):
        client.post("/accounts/tracking/", {"age_out": "120"})  # the APRS fields untouched
    p.refresh_from_db()
    assert p.aprs_live and p.age_out_minutes == 120 and sent == [1]
    r = client.post("/accounts/tracking/", {"aprs_form": "1", "aprs_ssids": "99"}, follow=True)
    assert "SSIDs are numbers" in r.content.decode()
    config.save({"enabled": False})
    UserPresence.objects.filter(user=sam).update(aprs_live=False)
    assert "Use my APRS position" not in client.get("/accounts/profile/").content.decode()


def test_profile_asks_for_a_callsign_first(client, monitor):
    pat = person("pat", None)
    client.force_login(pat)
    assert "Add your amateur radio callsign" in client.get("/accounts/profile/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_config_rf_only_option(admin_client, monitor):
    follower()
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{MON}/v1/census").respond(json={"rows": []})
        mock.put(f"{MON}/v1/config").respond(json={"applied_version": "x", "limits": {}})
        mock.get(f"{MON}/v1/status").respond(json={"connected": True})
        page = admin_client.get("/config/aprs/").content.decode()
        assert "Use only positions heard on RF" in page and "1 person uses it" in page
        admin_client.post("/config/aprs/save/", {"enabled": "on", "live_rf_only": "on",
                                                 "history": "full"})  # fmt: skip
        sent = json.loads(mock.calls[-2].request.content)
    assert config.get()["live_rf_only"]
    assert sent["follow"] == ["KD4SAM-*"]


def test_aprs_positions_marked_on_trail(client):
    sam = follower()
    presence.record_aprs(sam, 33.5, -86.8, timezone.now() - timedelta(minutes=1))
    client.force_login(sam)
    data = client.get(f"/people/{sam.pk}/trail/?format=json").json()
    assert data["points"][0]["aprs"] is True
