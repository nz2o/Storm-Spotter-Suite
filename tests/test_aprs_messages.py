"""APRS messages and bulletins (FR-175 to FR-177) and Mic-E emergencies on Slack (FR-173):
the monitor keeps them, the app files, shows and posts them. Receive-only throughout."""

import json
from datetime import timedelta

import pytest
import respx
from django.contrib.auth.models import Group
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.utils import timezone

from apps.accounts.models import User, UserPresence
from apps.aprs import config, messages, sync
from apps.aprs.models import AprsMessage
from apps.aprsmon import listen
from apps.aprsmon.keys import hash_key
from apps.aprsmon.models import Message, Monitor, Site, Station

from .test_nets import person

pytestmark = pytest.mark.django_db
MON = "http://aprs-api:8000"
ALABAMA = MultiPolygon(Polygon.from_bbox((-88.0, 32.0, -85.0, 34.5)), srid=4326)
KEY = "aprs_test-key-for-site-one"


# --- the monitor -------------------------------------------------------------------------------


@pytest.fixture
def site():
    return Site.objects.create(
        name="one", key_hash=hash_key(KEY), key_prefix=KEY[:12], area=ALABAMA,
        config={"history": "full", "measure_only": True, "retention_hours": 72,
                "watch": ["K4NWS-*"], "messages": {"to": ["KD4SAM-*"], "from": ["KD4SAM-9"]},
                "bulletins": True},
    )  # fmt: skip


def run(site, lines, now=None):
    Monitor.get()
    proc, now = listen.Processor(listen.load_sites()), now or timezone.now()
    for i, line in enumerate(lines):
        proc.feed(line, now + timedelta(seconds=40 * i))  # past the 30 s duplicate check
    listen.write(proc.take(now), now)
    return proc


def test_monitor_keeps_only_what_sites_asked_for(site):
    run(
        site,
        [
            "W1AW>APRS,TCPIP*,qAC,T2::K4NWS-3  :Net tonight 1900{12",  # to a watched call
            "W1AW>APRS,TCPIP*,qAC,T2::K4NWS-3  :Net tonight 1900{12",  # a retry: merged
            "W1AW>APRS,TCPIP*,qAC,T2::K4NWS-3  :ack12",  # an ack: not a message
            "W1AW>APRS,TCPIP*,qAC,T2::KD4SAM-7 :Call me{3",  # to someone who opted in
            "KD4SAM-9>APRS,WIDE1-1,qAR,W4GATE-10::W1AW     :On my way{4",  # from them
            "KD4SAM-7>APRS,qAR,W4X::W1AW     :not this SSID{5",  # from: only -9 asked
            "N0BODY>APRS,qAR,W4X::K4ABC    :nobody asked{6",
        ],
    )
    rows = {(m.source, m.addressee): m for m in Message.objects.all()}
    assert set(rows) == {("W1AW", "K4NWS-3"), ("W1AW", "KD4SAM-7"), ("KD4SAM-9", "W1AW")}
    club = rows[("W1AW", "K4NWS-3")]
    assert club.heard_count == 2 and club.msgno == "12" and club.site_ids == [site.pk]
    assert rows[("KD4SAM-9", "W1AW")].via_rf and rows[("KD4SAM-9", "W1AW")].igate == "W4GATE-10"


def test_bulletins_from_the_area_or_watched_senders(site):
    run(
        site,
        [
            "K4HOM>APRS,qAR,W4X:!3330.00N/08645.00W-QTH",  # heard in the area first
            "K4HOM>APRS,qAR,W4X::BLN1SKYWN:SKYWARN net active 146.88",
            "FAR>APRS,TCPIP*,qAC,T2::BLN1     :far away sender",  # position never heard
            "K4NWS-5>APRS,TCPIP*,qAC,T2::BLNA     :club notice",  # watched sender
            "K4HOM>APRS,qAR,W4X::NWS-WARN :relayed NWS",  # NWS: not kept
        ],
    )
    kept = sorted(Message.objects.values_list("addressee", flat=True))
    assert kept == ["BLN1SKYWN", "BLNA"]
    site.config = {**site.config, "bulletins": False}
    site.save()
    Message.objects.all().delete()
    run(site, ["K4NWS-5>APRS,TCPIP*,qAC,T2::BLNB     :off now"])
    assert not Message.objects.exists()


def test_filter_asks_for_messages_from_anywhere(site):
    terms = listen.build_filter(listen.load_sites()).split()
    assert terms[0].startswith("a/")
    assert "g/K4NWS*/KD4SAM*/BLN*" in terms and "b/KD4SAM-9" in terms


@pytest.mark.urls("spotter.urls_aprs")
def test_monitor_api_messages_and_emergencies(client, site):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {KEY}"}
    body = {"version": "v3", "history": "full", "watch": ["k4nws-*"],
            "messages": {"to": ["KD4SAM-*"], "from": []}, "bulletins": True,
            "area": json.loads(ALABAMA.geojson)}  # fmt: skip
    assert client.put("/v1/config", json.dumps(body), "application/json", **auth).status_code == 200
    site.refresh_from_db()
    assert site.config["watch"] == ["K4NWS-*"] and site.config["bulletins"] is True
    bad = client.put("/v1/config", json.dumps({**body, "messages": ["x"]}), "application/json",
                     **auth)  # fmt: skip
    assert bad.status_code == 400
    old = timezone.now() - timedelta(hours=3)
    run(site, ["W1AW>APRS,TCPIP*,qAC,T2::K4NWS    :old one{1"], now=old)
    run(site, ["W1AW>APRS,TCPIP*,qAC,T2::K4NWS    :new one{2"])
    got = client.get("/v1/messages", **auth).json()["messages"]  # default: the last hour
    assert [m["text"] for m in got] == ["new one"]
    since = (old - timedelta(minutes=1)).isoformat()
    got = client.get("/v1/messages", {"since": since}, **auth).json()["messages"]
    assert [m["text"] for m in got] == ["old one", "new one"]
    now = timezone.now()
    Station.objects.create(callsign="K4HELP-9", location="POINT(-86.8 33.5)", kind="moving",
                           packet_kind="mic_e", mice_status="Emergency", first_heard=now,
                           last_heard=now)  # fmt: skip
    Station.objects.create(callsign="K4OK-9", location="POINT(-86.8 33.5)", kind="moving",
                           packet_kind="mic_e", mice_status="En Route", first_heard=now,
                           last_heard=now)  # fmt: skip
    got = client.get("/v1/emergencies", **auth).json()["stations"]
    assert [s["callsign"] for s in got] == ["K4HELP-9"]


def test_housekeeping_deletes_old_messages(site):
    now = timezone.now()
    run(site, ["W1AW>APRS,TCPIP*,qAC,T2::K4NWS    :old{1"], now=now - timedelta(hours=80))
    run(site, ["W1AW>APRS,TCPIP*,qAC,T2::K4NWS    :new{2"], now=now)
    listen.housekeeping(listen.load_sites(), now)
    assert list(Message.objects.values_list("text", flat=True)) == ["new"]


# --- the app -----------------------------------------------------------------------------------


@pytest.fixture
def monitor(settings):
    settings.APRS_MONITOR_URL = MON
    settings.APRS_MONITOR_KEY = "aprs_site-key"
    config.save({"enabled": True, "watched": [
        {"call": "K4NWS", "any_ssid": True, "audience": "net_control", "slack_channel": "C0CLUB"},
        {"call": "W4ADM", "any_ssid": False, "audience": "admins", "slack_channel": ""},
    ], "bulletins": {"on": True, "show": True, "keep": "", "ignore": "TEST",
                     "slack_channel": "C0BLN"}})  # fmt: skip
    import redis

    r = redis.Redis.from_url(settings.REDIS_URL)
    for key in r.scan_iter("sss:aprs:*"):
        r.delete(key)
    return settings


def opted_in(name="sam", call="KD4SAM", choice="both", ssids=""):
    user = person(name, call)
    User.objects.filter(pk=user.pk).update(approval_status=User.Approval.APPROVED)
    UserPresence.objects.create(user=user, aprs_messages=choice, aprs_ssids=ssids)
    return User.objects.get(pk=user.pk)


def row(i, source, addressee, text, kind="message", via_rf=True, count=1, minutes=1):
    at = (timezone.now() - timedelta(minutes=minutes)).isoformat()
    return {"id": i, "kind": kind, "source": source, "addressee": addressee, "text": text,
            "msgno": str(i), "via_rf": via_rf, "igate": "W4GATE-10" if via_rf else "",
            "first_heard": at, "last_heard": at, "heard_count": count}  # fmt: skip


class FakeBot:
    def __init__(self):
        self.sent = []

    def post(self, channel, text, blocks):
        self.sent.append((channel, text))


@pytest.fixture
def bot(monkeypatch):
    fake = FakeBot()
    monkeypatch.setattr(messages, "_bot", lambda: fake)
    return fake


def test_sync_sends_watch_messages_and_bulletins(monitor):
    opted_in()
    opted_in("lee", "KD4LEE", choice="to", ssids="7")
    body = sync.body()
    assert body["watch"] == ["K4NWS-*", "W4ADM"]
    assert body["messages"] == {"to": ["KD4LEE-7", "KD4SAM-*"], "from": ["KD4SAM-*"]}
    assert body["bulletins"] is True


@respx.mock
def test_poll_files_messages_and_posts_to_slack(monitor, bot):
    sam = opted_in()
    User.objects.filter(pk=sam.pk).update(slack_user_id="U0SAM")
    respx.get(f"{MON}/v1/emergencies").respond(json={"stations": []})
    route = respx.get(f"{MON}/v1/messages").respond(json={"messages": [
        row(1, "W1AW", "K4NWS-2", "Net at 7 <b>"),
        row(2, "W1AW", "KD4SAM-7", "Call me", via_rf=False),
        row(3, "KD4SAM-9", "W1AW", "Will do"),
        row(4, "K4HOM", "BLN1SKYWN", "SKYWARN net active", kind="bulletin"),
        row(5, "K4HOM", "BLN2TEST", "ignored group", kind="bulletin"),
        row(6, "W1AW", "K4ZZZ", "nobody here asked"),
    ]})  # fmt: skip
    assert messages.poll() == 4
    by_id = {m.monitor_id: m for m in AprsMessage.objects.all()}
    assert set(by_id) == {1, 2, 3, 4}
    assert by_id[1].watched_call == "K4NWS" and by_id[1].to_user is None
    assert by_id[2].to_user == sam and not by_id[2].via_rf
    assert by_id[3].from_user == sam
    assert (by_id[4].bulletin_id, by_id[4].group) == ("1", "SKYWN")
    channels = [c for c, _ in bot.sent]
    assert channels == ["C0CLUB", "U0SAM", "C0BLN"]  # sent messages aren't DMed back
    assert "&lt;b&gt;" in bot.sent[0][1] and "internet only" in bot.sent[1][1]
    # Next poll: from the last one heard; a retry updates the count without posting again.
    route.respond(json={"messages": [row(1, "W1AW", "K4NWS-2", "Net at 7 <b>", count=3)]})
    assert messages.poll() == 0
    assert AprsMessage.objects.get(monitor_id=1).heard_count == 3 and len(bot.sent) == 3
    assert "since" in route.calls[-1].request.url.params


@respx.mock
def test_emergency_posted_once_an_hour(monitor, bot):
    config.save({"emergency": "highlight_slack", "emergency_channel": "C0EMERG"})
    respx.get(f"{MON}/v1/messages").respond(json={"messages": []})
    respx.get(f"{MON}/v1/emergencies").respond(json={"stations": [
        {"callsign": "K4HELP-9", "lat": 33.5, "lon": -86.8, "mice_status": "Emergency",
         "via_rf": True},
    ]})  # fmt: skip
    messages.poll()
    messages.poll()
    assert [c for c, _ in bot.sent] == ["C0EMERG"] and "EMERGENCY" in bot.sent[0][1]
    config.save({"emergency": "highlight"})
    assert messages.emergencies() == 0


def store(i, **kw):
    now = timezone.now()
    base = {"monitor_id": i, "kind": "message", "source": "W1AW", "addressee": "X",
            "text": f"text {i}", "first_heard": now, "last_heard": now}  # fmt: skip
    return AprsMessage.objects.create(**{**base, **kw})


def test_page_tabs_and_who_sees_what(client, monitor):
    sam = opted_in()
    lee = opted_in("lee", "KD4LEE")
    store(1, watched_call="K4NWS", text="club msg")
    store(2, watched_call="W4ADM", text="admin msg")
    store(3, to_user=sam, text="for sam")
    store(4, to_user=lee, text="for lee")
    store(5, kind="bulletin", addressee="BLN1", text="a bulletin")
    client.force_login(sam)
    page = client.get("/aprs/messages/").content.decode()
    assert "To me" in page and "From me" in page and "Bulletins" in page
    assert "Watched callsigns" not in page  # not net control
    assert "for sam" in page and "for lee" not in page
    assert "a bulletin" in client.get("/aprs/messages/?tab=bulletins").content.decode()
    watched = client.get("/aprs/messages/?tab=watched").content.decode()
    assert "club msg" not in watched  # falls back to their first tab
    ncs = opted_in("ncs", "K4NCS", choice="off")
    ncs.groups.add(Group.objects.get(name="net_control"))
    client.force_login(ncs)
    watched = client.get("/aprs/messages/?tab=watched").content.decode()
    assert "club msg" in watched and "admin msg" not in watched and "for sam" not in watched
    boss = opted_in("boss", "K4BOS", choice="off")
    boss.groups.add(Group.objects.get(name="administrator"))
    client.force_login(boss)
    watched = client.get("/aprs/messages/?tab=watched").content.decode()
    assert "club msg" in watched and "admin msg" in watched
    assert "APRS msgs" in client.get("/aprs/messages/?tab=watched").content.decode()
    # Nothing to see: no page, no link.
    config.save({"bulletins": {"on": False}})
    pat = opted_in("pat", "KD4PAT", choice="off")
    client.force_login(pat)
    assert client.get("/aprs/messages/").status_code == 404


def test_net_panel_recent(client, monitor):
    ncs = opted_in("ncs", "K4NCS", choice="off")
    ncs.groups.add(Group.objects.get(name="net_control"))
    store(1, watched_call="K4NWS", text="recent club msg")
    old = store(2, watched_call="K4NWS", text="old club msg")
    AprsMessage.objects.filter(pk=old.pk).update(first_heard=timezone.now() - timedelta(hours=3))
    client.force_login(ncs)
    panel = client.get("/aprs/messages/recent/").content.decode()
    assert "recent club msg" in panel and "old club msg" not in panel


def test_profile_setting_queues_sync(client, monitor, django_capture_on_commit_callbacks,
                                     monkeypatch):  # fmt: skip
    from apps.aprs import tasks

    sent = []
    monkeypatch.setattr(tasks.sync_monitor, "delay", lambda: sent.append(1))
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    page = client.get("/accounts/profile/").content.decode()
    assert 'name="aprs_messages"' in page
    with django_capture_on_commit_callbacks(execute=True):
        client.post("/accounts/tracking/", {"aprs_form": "1", "aprs_ssids": "",
                                            "aprs_messages": "to"})  # fmt: skip
    assert UserPresence.objects.get(user=sam).aprs_messages == "to" and sent == [1]
    r = client.post("/accounts/tracking/", {"aprs_form": "1", "aprs_messages": "bogus"},
                    follow=True)  # fmt: skip
    assert "Unknown choice" in r.content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_config_saves_watched_and_bulletins(admin_client, monitor):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{MON}/v1/census").respond(json={"rows": []})
        mock.put(f"{MON}/v1/config").respond(json={"applied_version": "x", "limits": {}})
        mock.get(f"{MON}/v1/status").respond(json={"connected": True})
        page = admin_client.get("/config/aprs/").content.decode()
        assert "Watched callsigns" in page and 'value="K4NWS"' in page
        admin_client.post("/config/aprs/save/", {
            "enabled": "on", "history": "full", "w_count": "2",
            "w_call_0": "K4NWS", "w_any_0": "on", "w_aud_0": "registered", "w_ch_0": "C0CLUB",
            "w_call_1": "W4ADM", "w_aud_1": "admins", "w_del_1": "on",
            "w_call_new": "n4new-2", "w_aud_new": "net_managers",
            "bln_on": "on", "bln_keep": "ares, skywn, toolong", "bln_channel": "#aprs",
            "message_days": "900", "emergency": "highlight_slack",
            "emergency_channel": "C0EMERG",
        })  # fmt: skip
        sent = json.loads(next(c.request.content for c in mock.calls
                               if c.request.method == "PUT"))  # fmt: skip
    cfg = config.get()
    assert [(w["call"], w["any_ssid"], w["audience"]) for w in cfg["watched"]] == [
        ("K4NWS", True, "registered"), ("N4NEW-2", False, "net_managers"),
    ]  # fmt: skip
    assert cfg["bulletins"]["keep"] == "ARES,SKYWN" and not cfg["bulletins"]["show"]
    assert cfg["bulletins"]["slack_channel"] == "#aprs" and cfg["message_days"] == 365
    assert cfg["emergency"] == "highlight_slack" and cfg["emergency_channel"] == "C0EMERG"
    assert sent["watch"] == ["K4NWS-*", "N4NEW-2"] and sent["bulletins"] is True


def test_purge_and_account_removal(monitor):
    from apps.accounts import removal

    sam = opted_in()
    store(1, to_user=sam)
    store(2, to_user=sam, watched_call="K4NWS")
    store(3, kind="bulletin", addressee="BLN1")
    old = store(4, watched_call="K4NWS")
    AprsMessage.objects.filter(pk=old.pk).update(last_heard=timezone.now() - timedelta(days=40))
    assert messages.purge() == 1
    removal._sign_in_data(sam)
    left = {m.monitor_id: m.to_user_id for m in AprsMessage.objects.all()}
    assert left == {2: None, 3: None}  # the watched copy stays, unowned
