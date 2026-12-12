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
    assert not club.entries.exists()  # it started today: removed
    older = entry(club, other, start_days=-5)
    client.post(f"/net/callsigns/{club.pk}/", {"do": "end", "entry": older.pk})
    older.refresh_from_db()
    assert older.ends_on < timezone.localdate() and callsigns.may_use(other, "W4CLB")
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


def test_standby_and_back(office):  # noqa: F811
    from django.db import IntegrityError, transaction

    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Watch net", [office], standby=True)
    assert net.is_standby and net.is_open and not net.is_active
    assert "opened on standby" in net.log.get(kind="activated").text
    service.check_in(net, ncs, "KD4ABC")  # check-ins still work on standby
    with pytest.raises(service.NetError, match="no organization is already open"):
        service.activate(person("two", "K4TWO", role=True), "Another", [office])
    with transaction.atomic(), pytest.raises(IntegrityError):
        Net.objects.create(name="x", status="active", activated_at=timezone.now())
    service.set_standby(net, ncs, False)
    net.refresh_from_db()
    assert net.is_active and net.log.first().kind == "resumed"
    assert service.last_station_id(net) == net.log.first().at  # the ID countdown restarts
    service.set_standby(net, ncs, True)
    net.refresh_from_db()
    assert net.is_standby and net.log.first().kind == "standby"
    service.secure(net, ncs)
    net.refresh_from_db()
    assert net.status == "secured"


def test_standby_buttons_on_the_net_page(client, office):  # noqa: F811
    from .test_net_views import act

    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [office])
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Stand by" in page and "ACTIVE" in page
    act(client, net, "standby")
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "STANDBY" in page and ">Activate<" in page
    assert "Net on standby" in client.get("/").content.decode()


def test_gmrs_channels(office):  # noqa: F811
    from decimal import Decimal

    from apps.nets import gmrs
    from apps.nets.models import Repeater

    assert gmrs.CHANNELS["1"] == Decimal("462.5625")
    assert gmrs.CHANNELS["8"] == Decimal("467.5625")
    assert gmrs.CHANNELS["22"] == gmrs.CHANNELS["22R"] == Decimal("462.7250")
    assert gmrs.clean("ch 18r") == "18R" and gmrs.clean("23") is None
    rpt = Repeater.objects.create(
        callsign="WRQB638", frequency_mhz=Decimal("462.6250"), offset_khz=5000,
        tone_type="ctcss", tone="141.3",
    )  # fmt: skip
    holder = person("holder", None, role=True)
    holder.gmrs_callsign = "WRQB638"
    holder.save()
    net = service.activate(holder, "GMRS", [office], service="gmrs", repeaters=[rpt])
    assert net.channel == "18R" and net.frequency_repeater == rpt
    assert net.frequency_label == "Channel 18R · 462.6250 MHz · WRQB638 · PL 141.3"
    service.set_frequency(net, holder, "20", qsy=True)
    net.refresh_from_db()
    assert (net.channel, net.frequency_mhz, net.frequency_repeater) == (
        "20",
        Decimal("462.6750"),
        None,
    )
    assert net.log.first().text.startswith("QSY from Channel 18R")
    with pytest.raises(service.NetError, match="GMRS channel"):
        service.set_frequency(net, holder, "146.88")
    from apps.nets.views import _channel_choices

    values = [v for v, _ in _channel_choices(net)]
    assert "18R WRQB638" in values and "17R" in values and "1" in values


def test_net_status_for_the_top_bar(client, office):  # noqa: F811
    viewer = person("view", "KD4VEW")
    client.force_login(viewer)
    assert client.get("/net/status/").json()["nets"] == []
    page = client.get("/").content.decode()
    assert "data-net-link" in page and 'data-net-sig=""' in page and "No net is open." in page
    net = service.activate(person("ncs", "K4NCS", role=True), "Wx", [office], standby=True)
    data = client.get("/net/status/").json()["net"]
    assert data == {"id": net.pk, "name": "Wx", "status": "standby", "ncs": "K4NCS",
                    "url": f"/net/{net.pk}/"}  # fmt: skip
    panel = client.get("/net/home-panel/").content.decode()
    assert "STANDBY" in panel and "Wx" in panel
    client.logout()
    assert client.get("/net/status/").json()["nets"] == []


def test_backup_trustees_and_authorizations_tab(client):
    trustee, backup, other = (
        person("trus", "W4TRU"),
        person("bak", "KD4BAK"),
        person("oth", "KD4OTH"),
    )
    club = authority("W4CLB", trustee=trustee)
    client.force_login(other)
    assert ">Authorizations<" not in client.get("/").content.decode()
    client.force_login(trustee)
    assert ">Authorizations<" in client.get("/").content.decode()
    client.post(f"/net/callsigns/{club.pk}/", {"do": "backup_add", "who": "kd4bak"})
    assert list(club.backup_trustees.all()) == [backup]
    client.force_login(backup)
    page = client.get("/").content.decode()
    assert ">Authorizations<" in page
    assert "W4CLB" in client.get("/net/callsigns/").content.decode()
    client.post(f"/net/callsigns/{club.pk}/", {"do": "add", "who": "KD4OTH"})
    assert callsigns.may_use(other, "W4CLB")
    assert not callsigns.may_use(backup, "W4CLB")  # keeps the list; doesn't get to use it
    # Only the trustee (or an administrator) names backups.
    bad = client.post(f"/net/callsigns/{club.pk}/", {"do": "backup_add", "who": "KD4OTH"})
    assert bad.status_code == 403
    client.force_login(trustee)
    client.post(f"/net/callsigns/{club.pk}/", {"do": "backup_remove", "user": backup.pk})
    assert not club.backup_trustees.exists()
    client.force_login(backup)
    assert client.get("/net/callsigns/").status_code == 403


def test_start_a_net_is_folded(client, office):  # noqa: F811
    client.force_login(person("nc", "K4NC", role=True))
    page = client.get("/net/").content.decode()
    assert '<details class="panel fold">' in page and "<h2>Start a net</h2>" in page
