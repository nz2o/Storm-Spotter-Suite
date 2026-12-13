"""GMRS channels typed on any net, and stations moving off and back on the net frequency
(owner requests 2026-12-12)."""

from decimal import Decimal

import pytest

from apps.nets import gmrs, service
from apps.nets.models import Repeater

from .test_nets import no_geocode, office, person, start  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


def act(client, net, name, data=None, **headers):
    return client.post(f"/net/{net.pk}/act/{name}/", data or {}, HTTP_HX_REQUEST="true", **headers)


@pytest.fixture
def on_air(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    pat = person("pat", "KD4PAT")
    service.check_in(net, ncs, "KD4PAT", kind="mobile")  # linked to pat by the callsign
    service.check_in(net, ncs, "N4XYZ")
    station = net.stations.get(callsign="KD4PAT")
    assert station.user == pat
    return net, ncs, pat, station, net.stations.get(callsign="N4XYZ")


def test_channel_words():
    assert gmrs.named("ch7") and gmrs.named("Ch 7") and gmrs.named("channel 18R")
    assert gmrs.named("GMRS 7") and gmrs.named("gmrs ch 22")
    assert not gmrs.named("7") and not gmrs.named("146.52") and not gmrs.named("ch 23")
    assert gmrs.clean("GMRS ch 15r") == "15R"


def test_ch_7_on_an_amateur_net_is_the_gmrs_frequency(on_air):
    net, ncs, *_ = on_air
    service.set_frequency(net, ncs, "ch7")
    net.refresh_from_db()
    assert (net.channel, net.frequency_mhz) == ("", Decimal("462.7125"))  # channels: GMRS nets
    assert net.frequency_label == "462.7125 MHz · GMRS channel 7"
    assert net.log.first().text == "Net on 462.7125 MHz · GMRS channel 7"
    service.set_frequency(net, ncs, "146.88", qsy=True)
    net.refresh_from_db()
    assert net.frequency_label == "146.8800 MHz"
    assert net.log.first().text == "QSY from 462.7125 MHz · GMRS channel 7 to 146.8800 MHz"


def test_describing_where_a_station_went(on_air):
    net, *_ = on_air
    Repeater.objects.create(callsign="W4SHL", frequency_mhz="146.8800")
    describe = service.describe_frequency
    assert describe(net, "ch 7") == ("462.7125 MHz · GMRS channel 7", Decimal("462.7125"))
    assert describe(net, "146.52") == ("146.5200 MHz", Decimal("146.5200"))
    assert describe(net, "146.88") == ("146.8800 MHz · W4SHL", Decimal("146.8800"))
    assert describe(net, "phone patch") == ("phone patch", None)
    assert describe(net, "2 meters") == ("2 meters", None)  # not read as 2 MHz
    with pytest.raises(service.NetError, match="Say where"):
        describe(net, "  ")


def test_a_station_logs_itself_off_and_back_on(client, on_air):
    net, _, pat, station, other = on_air
    client.force_login(pat)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Moving off frequency" in page
    assert act(client, net, "off_frequency", {"to": "ch 7"})["X-Net-Result"] == "ok"
    station.refresh_from_db()
    assert station.off_freq_to == "462.7125 MHz · GMRS channel 7"
    assert station.off_freq_mhz == Decimal("462.7125") and station.off_freq_since
    entry = net.log.first()
    assert (entry.kind, entry.station_callsign) == ("off_frequency", "KD4PAT")
    assert entry.text == "to 462.7125 MHz · GMRS channel 7"
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "You're off net frequency: 462.7125 MHz · GMRS channel 7" in page
    assert "Back on net frequency" in page
    # Someone who isn't net control can't move another station.
    response = act(client, net, "off_frequency", {"to": "146.52", "station": other.pk})
    assert response["X-Net-Result"] == "error"
    other.refresh_from_db()
    assert other.off_freq_to == ""
    assert act(client, net, "on_frequency")["X-Net-Result"] == "ok"
    station.refresh_from_db()
    assert station.off_freq_to == "" and station.off_freq_since is None
    entry = net.log.first()
    assert entry.kind == "on_frequency"
    assert entry.text.startswith("from 462.7125 MHz · GMRS channel 7")
    assert act(client, net, "on_frequency")["X-Net-Result"] == "error"  # already back


def test_net_control_logs_a_station_off_from_the_roster(client, on_air):
    net, ncs, _, _, other = on_air
    client.force_login(ncs)
    response = act(client, net, "off_frequency", {"station": other.pk}, HTTP_HX_PROMPT="146.52")
    assert response["X-Net-Result"] == "ok"
    other.refresh_from_db()
    assert other.off_freq_to == "146.5200 MHz"
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Off net frequency → <b>146.5200 MHz</b>" in page and "Back on freq" in page
    act(client, net, "on_frequency", {"station": other.pk})
    other.refresh_from_db()
    assert other.off_freq_to == ""


def test_not_checked_in_people_cannot(client, on_air):
    net, *_ = on_air
    client.force_login(person("stranger", "KD4ZZZ"))
    assert act(client, net, "off_frequency", {"to": "146.52"}).status_code == 403
