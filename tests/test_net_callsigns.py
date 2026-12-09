"""Net services (amateur / GMRS / chat), net types, and operating as another callsign
(owner request 2026-12-08)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts import callsigns
from apps.accounts.models import CallsignAuthority, CallsignAuthorization
from apps.nets import config, service
from apps.nets.models import LogEntry, Net, NetType

from .test_nets import office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def authority(call, mode="allow", trustee=None):
    return CallsignAuthority.objects.create(callsign=call, mode=mode, trustee=trustee)


def entry(auth, user, start_days=-1, end_days=None):
    today = timezone.localdate()
    return CallsignAuthorization.objects.create(
        authority=auth, user=user, starts_on=today + timedelta(days=start_days),
        ends_on=today + timedelta(days=end_days) if end_days is not None else None,
    )  # fmt: skip


def test_net_types_seeded_with_traffic_and_nts():
    codes = set(NetType.objects.values_list("code", flat=True))
    assert {"check_in", "weather", "training", "emergency", "traffic", "nts"} <= codes


def test_own_callsign_always_allowed():
    nz2o = person("casey", "NZ2O")
    assert callsigns.may_use(nz2o, "nz2o")
    assert callsigns.amateur_choices(nz2o) == ["NZ2O"]
    assert not callsigns.may_use(nz2o, "K4NWS")  # no list: nobody else


def test_allow_list_follows_dates():
    nz2o, other = person("casey", "NZ2O"), person("other", "KD4OTH")
    k4nws = authority("K4NWS")
    row = entry(k4nws, nz2o, start_days=-5, end_days=5)
    assert callsigns.may_use(nz2o, "K4NWS")
    assert callsigns.amateur_choices(nz2o) == ["NZ2O", "K4NWS"]
    assert not callsigns.may_use(other, "K4NWS")
    row.ends_on = timezone.localdate() - timedelta(days=1)
    row.save()
    assert not callsigns.may_use(nz2o, "K4NWS")
    entry(k4nws, other, start_days=3)  # not started yet
    assert not callsigns.may_use(other, "K4NWS")


def test_deny_list_and_trustee():
    trustee, a, b = person("trus", "W4TRU"), person("aa", "KD4AAA"), person("bb", "KD4BBB")
    club = authority("W4CLB", mode="deny", trustee=trustee)
    entry(club, b)
    assert callsigns.may_use(a, "W4CLB") and "W4CLB" in callsigns.amateur_choices(a)
    assert not callsigns.may_use(b, "W4CLB") and "W4CLB" not in callsigns.amateur_choices(b)
    assert not callsigns.may_use(person("nocall", None), "W4CLB")  # needs a licence
    entry(club, trustee)  # the trustee may always use it
    assert callsigns.may_use(trustee, "W4CLB")


def test_activate_as_authorized_callsign(office):  # noqa: F811
    nz2o = person("casey", "NZ2O", role=True)
    entry(authority("K4NWS"), nz2o)
    weather = NetType.objects.get(code="weather")
    net = service.activate(nz2o, "Wx", [office], net_type=weather, acting_as="k4nws")
    shift = net.current_shift()
    assert (shift.user, shift.callsign) == (nz2o, "K4NWS")
    first = net.log.filter(kind=LogEntry.Kind.ACTIVATED).get()
    assert first.station_callsign == "K4NWS" and "operated by NZ2O" in first.text
    assert "Weather / SKYWARN net activated on Amateur radio" in first.text


def test_cannot_activate_as_unauthorized_callsign(office):  # noqa: F811
    nz2o = person("casey", "NZ2O", role=True)
    with pytest.raises(service.NetError, match="aren't authorized to operate as K4NWS"):
        service.activate(nz2o, "Wx", [office], acting_as="K4NWS")
    assert not Net.objects.exists()


def test_take_over_as(office):  # noqa: F811
    net = service.activate(person("first", "K4ONE", role=True), "Wx", [office])
    nz2o = person("casey", "NZ2O", role=True)
    entry(authority("K4NWS"), nz2o)
    service.take_over(net, nz2o, "K4NWS")
    assert net.current_shift().callsign == "K4NWS"
    assert net.log.first().text == "K4NWS took over as NCS from K4ONE."


def test_gmrs_net_with_unit_numbers(office):  # noqa: F811
    holder = person("holder", None, role=True)
    holder.gmrs_callsign = "WRQB638/1"
    holder.save()
    spouse = person("spouse", None)
    spouse.gmrs_callsign = "WRQB638/2"  # self-declared family unit
    spouse.save()
    net = service.activate(holder, "GMRS net", [office], service="gmrs")
    assert net.current_shift().callsign == "WRQB638/1"
    service.check_in(net, holder, "wrqb638/2")
    station = net.stations.get()
    assert (station.callsign, station.user) == ("WRQB638/2", spouse)
    assert config.id_minutes(net) == 15
    with pytest.raises(service.NetError, match="GMRS callsign"):
        service.activate(person("x", "KD4XXX", role=True), "G", [office], service="gmrs")


def test_chat_net_checks_in_by_name(office):  # noqa: F811
    ncs = person("ncs", None, role=True)
    pat = person("pat", "KD4PAT")
    net = service.activate(ncs, "Chat net", [office], service="chat")
    assert net.current_shift().callsign == "Ncs Op"
    assert config.id_minutes(net) == 0
    done = service.check_in_many(net, ncs, "Pat Op, Someone Else")
    assert done == ["Pat Op", "Someone Else"]
    linked = net.stations.get(name="Pat Op")
    assert linked.callsign == "" and linked.user == pat and linked.label == "Pat Op"
    assert net.stations.get(name="Someone Else").user is None
    service.check_in(net, ncs, "pat op", kind="mobile")  # the same person again: updated
    assert net.stations.filter(checked_out_at__isnull=True).count() == 2
    assert net.log.first().station_callsign == "pat op"
    service.add_note(net, ncs, "Someone Else", "Has traffic")
    assert net.log.first().station_callsign == "Someone Else"


def test_start_page_offers_services_and_operate_as(client, office):  # noqa: F811
    from .test_nets import warning

    nz2o = person("casey", "NZ2O", role=True)
    entry(authority("K4NWS"), nz2o)
    client.force_login(nz2o)
    page = client.get("/net/").content.decode()
    assert "NTS traffic" in page and 'name="acting_as_amateur"' in page and "K4NWS" in page
    assert "GMRS callsign on your profile" in page
    warning(office)
    nts = NetType.objects.get(code="nts")
    client.post("/net/start/", {
        "name": "NTS", "offices": ["BMX"], "net_type": nts.pk, "service": "amateur",
        "acting_as_amateur": "K4NWS",
    })  # fmt: skip
    net = Net.objects.get()
    assert (net.net_type, net.current_shift().callsign) == (nts, "K4NWS")
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Amateur radio" in page and "NTS traffic" in page


def test_callsign_page_for_trustee_and_admin(client):
    trustee, other = person("trus", "W4TRU"), person("other", "KD4OTH")
    club = authority("W4CLB", trustee=trustee)
    client.force_login(other)
    assert client.get("/net/callsigns/").status_code == 403
    assert (
        client.post(f"/net/callsigns/{club.pk}/", {"do": "add", "who": "KD4OTH"}).status_code == 403
    )
    client.force_login(trustee)
    page = client.get("/net/callsigns/").content.decode()
    assert "W4CLB" in page
    client.post(f"/net/callsigns/{club.pk}/", {"do": "add", "who": "kd4oth", "note": "Field Day"})
    assert callsigns.may_use(other, "W4CLB")
    client.post(f"/net/callsigns/{club.pk}/", {"do": "mode", "mode": "deny"})
    club.refresh_from_db()
    assert club.mode == "deny" and not callsigns.may_use(other, "W4CLB")
    row = club.entries.get()
    client.post(f"/net/callsigns/{club.pk}/", {"do": "end", "entry": row.pk})
    assert callsigns.may_use(other, "W4CLB")  # no longer denied
    # Only administrators add callsigns or change trustees.
    assert client.post("/net/callsigns/add/", {"callsign": "K4NEW"}).status_code == 403
    client.post(f"/net/callsigns/{club.pk}/", {"do": "trustee", "trustee": "KD4OTH"})
    club.refresh_from_db()
    assert club.trustee == trustee
    admin = person("boss", "K4BOS")
    admin.is_superuser = True
    admin.save()
    client.force_login(admin)
    client.post("/net/callsigns/add/", {"callsign": "k4nws", "mode": "allow", "trustee": "W4TRU"})
    assert CallsignAuthority.objects.get(callsign="K4NWS").trustee == trustee
    assert "K4NWS" in client.get("/net/callsigns/").content.decode()


def test_account_removal_clears_lists_and_chat_names(office):  # noqa: F811
    from apps.accounts import removal

    boss = person("boss", "K4BOS")
    boss.is_superuser = True
    boss.save()
    trustee, other = person("trus", "W4TRU"), person("other", "KD4OTH")
    club = authority("W4CLB", trustee=trustee)
    entry(club, other)
    net = service.activate(person("ncs", None, role=True), "Chat", [office], service="chat")
    service.check_in(net, net.current_shift().user, "Other Op")
    removal.remove_user(other, boss, "other", "anonymize")
    removal.remove_user(trustee, boss, "other", "anonymize")
    club.refresh_from_db()
    assert not club.entries.exists() and club.trustee is None
    station = net.stations.get()
    assert station.user is None and station.name.startswith("Removed account")
    assert not net.log.filter(station_callsign__iexact="Other Op").exists()
    assert not net.log.filter(text__icontains="Other Op").exists()
