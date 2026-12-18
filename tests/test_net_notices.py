"""Net notices to Slack, cancelling nets, and the join link (owner requests 2026-12-10)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from apps.nets import config, notify, schedules, service
from apps.nets.models import Net, NetSchedule, NetType
from apps.slack.models import RelayStream

from .test_net_views import act
from .test_nets import office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
CHI = ZoneInfo("America/Chicago")


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(notify, "post", lambda stream, text: out.append((stream.code, text)))
    return out


@pytest.fixture
def notices_on(django_capture_on_commit_callbacks, monkeypatch):
    from apps.nets import tasks

    monkeypatch.setattr(tasks.notify_net, "delay", lambda *a: tasks.notify_net(*a))
    monkeypatch.setattr(tasks.notify_schedule, "delay", lambda *a: tasks.notify_schedule(*a))
    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: None)
    config.save(None, notice_stream=RelayStream.objects.first().code)
    return django_capture_on_commit_callbacks


def test_open_secure_notices(client, office, sent, notices_on):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    client.force_login(ncs)
    with notices_on(execute=True):
        client.post("/net/start/", {
            "name": "Storm net", "service": "amateur", "offices": [office.code],
            "net_type": NetType.objects.get(code="weather").pk, "acting_as_amateur": "K4NCS",
        })  # fmt: skip
    net = Net.objects.get()
    assert len(sent) == 1 and "*Storm net*" in sent[0][1] and "is active" in sent[0][1]
    assert "NCS K4NCS" in sent[0][1] and f"/net/{net.pk}/|Join the net>" in sent[0][1]
    service.check_in(net, ncs, "KD4ABC")
    with notices_on(execute=True):
        act(client, net, "secure")
    assert "secured" in sent[1][1] and "1 station checked in" in sent[1][1]


def test_notices_off_by_default(client, office, sent, django_capture_on_commit_callbacks):  # noqa: F811
    client.force_login(person("ncs", "K4NCS", role=True))
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        client.post("/net/start/", {
            "name": "Storm net", "service": "amateur", "offices": [office.code],
            "net_type": NetType.objects.get(code="weather").pk,
        })  # fmt: skip
    assert Net.objects.exists() and callbacks == [] and sent == []


def test_cancel_only_while_no_one_checked_in(client, office, sent, notices_on):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Quiet net", [office])
    client.force_login(ncs)
    assert "Cancel net" in client.get(f"/net/{net.pk}/").content.decode()
    service.check_in(net, ncs, "KD4ABC")
    assert "Cancel net" not in client.get(f"/net/{net.pk}/").content.decode()
    assert act(client, net, "cancel").status_code == 403
    net.refresh_from_db()
    assert net.is_open
    with pytest.raises(service.NetError, match="secure the net instead"):
        service.cancel(net, ncs)


def test_cancel_and_notice(client, office, sent, notices_on):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Quiet net", [office])
    client.force_login(ncs)
    with notices_on(execute=True):
        act(client, net, "cancel", reason="No check-ins.")
    net.refresh_from_db()
    assert net.is_cancelled and not net.is_open and net.secured_at is not None
    assert net.log.first().text == "Net cancelled. No check-ins."
    assert sent[-1][1].startswith(":x: *Quiet net*") and "cancelled: No check-ins." in sent[-1][1]
    page = client.get("/net/").content.decode()
    assert "cancelled</span>" in page


def make_schedule(**kw):
    defaults = dict(
        name="Tuesday net", net_type=NetType.objects.get(code="check_in"),
        start_date=date(2026, 12, 8), start_time=time(19, 30), time_zone="America/Chicago",
        recurrence="weekly", weekdays=[1],
    )  # fmt: skip
    defaults.update(kw)
    return NetSchedule.objects.create(**defaults)


def test_waiting_net_cancelled_and_taken_notice(client, office, sent, notices_on):  # noqa: F811
    s = make_schedule()
    start = datetime(2026, 12, 8, 19, 30, tzinfo=CHI)
    schedules.run(now=start + timedelta(seconds=10))
    net = Net.objects.get()
    assert sent == []  # opening by itself, waiting for an NCS: no notice
    nc = person("nc", "K4NC", role=True)
    client.force_login(nc)
    with notices_on(execute=True):
        act(client, net, "take_over", acting_as="K4NC")
    assert "is active" in sent[-1][1] and f"/net/{net.pk}/" in sent[-1][1]
    assert s.pk


def test_cancel_occurrence_ahead(client, office, sent, notices_on):  # noqa: F811
    s = make_schedule(remind_minutes=15, remind_stream=RelayStream.objects.first())
    nc = person("nc", "K4NC", role=True)
    client.force_login(nc)
    # The next Tuesday 19:30 Chicago time still ahead (a fixed date would fall behind: past
    # cancellations are dropped after 2 days).
    local = timezone.now().astimezone(CHI)
    day = local.date() + timedelta(days=(1 - local.weekday()) % 7 or 7)
    at = datetime(day.year, day.month, day.day, 19, 30, tzinfo=CHI)
    with notices_on(execute=True):
        client.post(f"/net/schedules/{s.pk}/cancel/", {"at": at.isoformat()})
    s.refresh_from_db()
    label = f"on {at:%a %b} {at.day} 19:30 {at:%Z} is cancelled"
    assert s.cancelled_for == [at] and label in sent[-1][1]
    count = len(sent)
    assert schedules.run(now=at - timedelta(minutes=15) + timedelta(seconds=5)) == []
    assert schedules.run(now=at + timedelta(seconds=5)) == []
    assert not Net.objects.exists() and len(sent) == count
    with notices_on(execute=True):
        client.post(f"/net/schedules/{s.pk}/cancel/", {"at": at.isoformat(), "restore": "1"})
    s.refresh_from_db()
    assert s.cancelled_for == [] and "is back on" in sent[-1][1]
    plain = person("plain", "K4PLN")
    client.force_login(plain)
    assert client.post(f"/net/schedules/{s.pk}/cancel/", {"at": at.isoformat()}).status_code == 403


def test_join_link(client, office):  # noqa: F811
    s = make_schedule()
    client.force_login(person("v", "KD4VVV"))
    response = client.get(f"/net/join/?schedule={s.pk}")
    assert response["Location"] == "/net/"
    schedules.run(now=datetime(2026, 12, 8, 19, 30, 10, tzinfo=CHI))
    net = Net.objects.get()
    assert client.get(f"/net/join/?schedule={s.pk}")["Location"] == f"/net/{net.pk}/"
    assert client.get("/net/join/")["Location"] == f"/net/{net.pk}/"


def test_traffic_destination(client, office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Traffic net", [office])
    client.force_login(ncs)
    act(client, net, "note", callsign="kd4abc", text="Message for the EOC", traffic="1",
        to_station="w4eoc")  # fmt: skip
    act(client, net, "note", text="Plain note", to_station="w4eoc")  # not traffic: no "to"
    traffic, note = net.log.filter(kind__in=["traffic", "note"]).order_by("at", "pk")
    assert (traffic.station_callsign, traffic.to_station) == ("KD4ABC", "W4EOC")
    assert note.to_station == ""
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "→ W4EOC" in page and 'name="to_station"' in page


def test_ncs_pins_go_on_the_trail(client, office):  # noqa: F811
    from apps.accounts.models import LocationFix

    ncs = person("ncs", "K4NCS", role=True)
    spotter = person("spot", "KD4SPT")
    net = service.activate(ncs, "Storm net", [office])
    service.check_in(net, ncs, "KD4SPT", "mobile", lat="33.5", lon="-86.8")
    station = net.stations.get()
    service.set_location(net, ncs, station.pk, "33.6", "-86.7")
    service.check_in(net, ncs, "KD4OTH", "fixed", lat="33.1", lon="-86.1")  # no account: none
    fixes = list(LocationFix.objects.filter(user=spotter).order_by("at", "id"))
    assert [(round(f.location.y, 1), f.source, f.status) for f in fixes] == [
        (33.5, "ncs", "mobile"), (33.6, "ncs", "mobile"),
    ]  # fmt: skip
    assert LocationFix.objects.count() == 2
    client.force_login(spotter)
    data = client.get(f"/people/{spotter.pk}/trail/?format=json").json()
    assert [p["ncs"] for p in data["points"]] == [True, True]


def test_log_note_on_the_map(client, office, monkeypatch, django_capture_on_commit_callbacks):  # noqa: F811,E501
    from apps.nets import tasks

    looked = []
    monkeypatch.setattr(tasks.locate_note, "delay", lambda pk: looked.append(pk))
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Storm net", [office])
    client.force_login(ncs)
    act(client, net, "note", text="Tree down on US-31", place="Pelham", lat="33.29", lon="-86.81")
    with django_capture_on_commit_callbacks(execute=True):
        act(client, net, "note", text="Flooding", place="Somewhere Unknown")
    pinned = net.log.get(text="Tree down on US-31")
    typed = net.log.get(text="Flooding")
    assert round(pinned.location.y, 2) == 33.29 and pinned.location_text == "Pelham"
    assert typed.location is None and looked == [typed.pk]
    act(client, net, "note_locate", entry=typed.pk, lat="33.4", lon="-86.9")
    typed.refresh_from_db()
    assert round(typed.location.x, 1) == -86.9
    notes = client.get(f"/net/{net.pk}/map/").json()["notes"]["features"]
    assert {f["properties"]["text"] for f in notes} == {"Tree down on US-31", "Flooding"}
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "data-note-focus" in page and 'data-pin-entry="' in page and "📍 Pelham" in page
    assert act(client, net, "note_locate", entry=net.log.get(kind="activated").pk,
               lat="1", lon="1").headers.get("X-Net-Result") != "ok"  # fmt: skip


def test_check_in_link(client, office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    pat = person("pat", "KD4PAT")
    pat.first_name, pat.last_name = "Pat", "Doe"
    pat.save()
    net = service.activate(ncs, "Storm net", [office])
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert f"/net/{net.pk}/check-in/" in page and "Check-in link" in page
    client.force_login(pat)
    assert "Check me in" in client.get(f"/net/{net.pk}/").content.decode()
    form = client.get(f"/net/{net.pk}/check-in/").content.decode()
    assert "Pat Doe" in form and "online" in form
    r = client.post(f"/net/{net.pk}/check-in/", {"kind": "mobile", "location": ""})
    assert r["Location"] == f"/net/{net.pk}/"
    station = net.stations.get()
    assert (station.user, station.name, station.callsign, station.online, station.status) == (
        pat, "Pat Doe", "", True, "mobile")  # fmt: skip
    assert "checked in (online)" in net.log.first().text
    client.post(f"/net/{net.pk}/check-in/", {"kind": "fixed"})  # twice: still one
    assert net.stations.count() == 1
    assert "checked in as" in client.get(f"/net/{net.pk}/check-in/").content.decode()
    # Net control hears them on the air: the same check-in, now by callsign.
    service.check_in(net, ncs, "KD4PAT", "mobile")
    station.refresh_from_db()
    assert net.stations.count() == 1 and (station.callsign, station.online) == ("KD4PAT", False)
    # Signed out: sent to sign in; a closed net: no form.
    client.logout()
    assert "/accounts/login/" in client.get(f"/net/{net.pk}/check-in/")["Location"]
    service.secure(net, ncs)
    client.force_login(pat)
    assert "has been secured" in client.get(f"/net/{net.pk}/check-in/").content.decode()


def test_check_in_link_chat_net(client, office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Chat net", [office], service="chat",
                           net_type=NetType.objects.get(code="check_in"))  # fmt: skip
    viewer = person("v", None)
    client.force_login(viewer)
    client.post(f"/net/{net.pk}/check-in/", {"kind": "fixed"})
    station = net.stations.get()
    assert station.label == viewer.get_full_name() and "(online)" not in net.log.first().text
    client.force_login(person("v2", None))
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "online</span>" not in page  # no chip on a chat net
