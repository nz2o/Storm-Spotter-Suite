"""Net control pages: start, the polling endpoint, actions and who may use them."""

import pytest
from django.contrib.auth.models import Group

from apps.nets import service
from apps.nets.models import Net
from apps.reports.models import CasualtyReport

from .test_nets import make_report, office, person, warning  # noqa: F401  (fixture)
from .test_reports import spotter  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_geocode(monkeypatch):
    from apps.nets import tasks

    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: None)


@pytest.fixture
def ncs(office):  # noqa: F811
    return person("ncs", "K4NCS", role=True)


@pytest.fixture
def net(ncs, office):  # noqa: F811
    return service.activate(ncs, "Tuesday net", [office])


def act(client, net, name, **data):
    return client.post(f"/net/{net.pk}/act/{name}/", data, HTTP_HX_REQUEST="true")


def test_signed_out_sent_to_sign_in(client):
    assert client.get("/net/")["Location"].startswith("/accounts/login/")


def test_start_from_the_page_under_a_warning(client, spotter, office):  # noqa: F811
    client.force_login(spotter)
    page = client.get("/net/").content.decode()
    assert "Activate the net" not in page and "watch or warning" in page
    warning(office)
    page = client.get("/net/").content.decode()
    assert "Activate the net" in page and "Tornado Warning" in page
    response = client.post("/net/start/", {"name": "Severe net", "offices": ["BMX"]})
    net = Net.objects.get()
    assert response["Location"] == f"/net/{net.pk}/"
    assert net.opened_under is not None and net.current_shift().callsign == "KD4PAT"
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Severe net" in page and "ACTIVE" in page and "Callsign, then Enter" in page


def test_second_start_goes_to_the_active_net(client, net, office):  # noqa: F811
    other = person("two", "K4TWO", role=True)
    client.force_login(other)
    response = client.post("/net/start/", {"name": "Another", "offices": ["BMX"]})
    assert response["Location"] == f"/net/{net.pk}/"
    assert Net.objects.count() == 1


def test_viewer_sees_no_controls_and_cannot_act(client, spotter, net):  # noqa: F811
    client.force_login(spotter)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Tuesday net" in page and "Callsign, then Enter" not in page
    assert "Secure net" not in page and "Take over NCS" not in page
    assert act(client, net, "check_in", callsign="KD4ABC").status_code == 403
    assert act(client, net, "take_over").status_code == 403


def test_actions_update_the_panels(client, ncs, net):
    client.force_login(ncs)
    response = act(client, net, "check_in", callsign="kd4abc", status="standby")
    assert response.status_code == 200 and response["X-Net-Result"] == "ok"
    body = response.content.decode()
    assert 'id="net-stations" hx-swap-oob="true"' in body and "KD4ABC" in body
    assert 'id="net-log"' in body and "Check in" in body
    bad = act(client, net, "check_in", callsign="?!")
    assert bad["X-Net-Result"] == "error" and "Enter a callsign" in bad.content.decode()
    station = net.stations.get()
    act(client, net, "check_out", station=station.pk)
    assert net.stations.get().checked_out_at is not None
    act(client, net, "note", callsign="KD4ABC", text="Wall cloud west of town")
    assert net.log.filter(kind="note").exists()


def test_poll_answers_204_when_nothing_changed(client, ncs, net):
    client.force_login(ncs)
    first = client.get(f"/net/{net.pk}/poll/")
    assert first.status_code == 200
    version = first.content.decode().split("?v=")[1].split('"')[0]
    assert client.get(f"/net/{net.pk}/poll/", {"v": version}).status_code == 204
    service.add_note(net, ncs, "", "something")
    assert client.get(f"/net/{net.pk}/poll/", {"v": version}).status_code == 200


def test_take_over_and_secure_by_post(client, spotter, office):  # noqa: F811
    warning(office)
    net = service.activate(spotter, "Net", [office])
    boss = person("boss", "K4BOS")
    boss.groups.add(Group.objects.get(name="net_control"))
    client.force_login(boss)
    assert act(client, net, "take_over").status_code == 200
    assert net.current_shift().user == boss
    response = act(client, net, "secure")
    assert response["HX-Redirect"] == f"/net/{net.pk}/"
    net.refresh_from_db()
    assert net.status == "secured"
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "SECURED" in page and "Callsign, then Enter" not in page


def test_queue_verify_and_disposition(client, ncs, net):
    report = make_report()
    CasualtyReport.objects.create(report=report, injuries=2, notes="secret casualty note")
    row = service.attach_report(net, report)
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "NEW" in page and "Verify" in page
    assert "secret casualty note" not in page and "injur" not in page.lower()
    act(client, net, "verify", row=row.pk)
    response = act(client, net, "disposition", row=row.pk, value="relayed")
    assert "RELAYED" in response.content.decode()
    data = client.get(f"/net/{net.pk}/map/").json()
    (feature,) = data["reports"]["features"]
    assert feature["properties"]["state"] == "relayed"
    assert "secret" not in str(data)


def test_add_report_by_number(client, ncs, net):
    from django.contrib.gis.geos import Point

    far = make_report(location=Point(-80, 40, srid=4326))
    client.force_login(ncs)
    act(client, net, "add_report", report=str(far.pk))
    assert net.queue.filter(report=far, added="manual").exists()
    again = act(client, net, "add_report", report=str(far.pk))
    assert "already in the queue" in again.content.decode()


def test_map_layers(client, ncs, net):
    from django.contrib.gis.geos import Point

    service.check_in(net, ncs, "KD4ABC", "mobile")
    net.stations.update(location=Point(-86.7, 33.4, srid=4326))
    client.force_login(ncs)
    data = client.get(f"/net/{net.pk}/map/").json()
    (station,) = data["stations"]["features"]
    assert station["properties"] == {
        "callsign": "KD4ABC",
        "status": "mobile",
        "place": "",
        "since": station["properties"]["since"],
    }


def test_home_shows_active_net_log(client, spotter, net):  # noqa: F811
    client.force_login(spotter)
    page = client.get("/").content.decode()
    assert "Tuesday net" in page and f"/net/{net.pk}/log/recent/" in page
    assert "Net activated" in client.get(f"/net/{net.pk}/log/recent/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_console_nets_and_role(admin_client, spotter):  # noqa: F811
    page = admin_client.get("/config/nets/").content.decode()
    assert "Who may start a net" in page
    admin_client.post(
        "/config/nets/", {"start_rule": "role", "poll_seconds": "10", "recent_checkouts": "5"}
    )
    from apps.nets import config

    assert config.get() == {"start_rule": "role", "poll_seconds": 10, "recent_checkouts": 5}
    admin_client.post(f"/config/accounts/{spotter.pk}/net-control/", {"on": "1"})
    assert spotter.groups.filter(name="net_control").exists()
    assert "NCS role" in admin_client.get("/config/accounts/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_repeater_admin_and_map_layer(admin_client, client):
    response = admin_client.post(
        "/nets/repeater/add/",
        {
            "callsign": "w4shl",
            "frequency_mhz": "146.88",
            "offset_khz": "-600",
            "tone_type": "ctcss",
            "tone": "88.5",
            "city": "Pelham",
            "state": "AL",
            "notes": "",
            "is_active": "on",
            "latitude": "33.33",
            "longitude": "-86.79",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    from apps.core import mapdata
    from apps.nets.models import Repeater

    repeater = Repeater.objects.get()
    assert repeater.callsign == "W4SHL" and repeater.summary == "146.8800 MHz · −600 kHz · PL 88.5"
    (feature,) = mapdata.repeater_features()
    assert feature["geometry"]["coordinates"] == [-86.79, 33.33]
    page = admin_client.get(f"/nets/repeater/{repeater.pk}/change/").content.decode()
    assert 'value="33.33"' in page


def test_home_button_on_every_public_page(client, spotter):  # noqa: F811
    client.force_login(spotter)
    page = client.get("/net/").content.decode()
    assert 'class="brand" href="/"' in page and 'class="home-link"' in page
    assert 'class="home-link on"' in client.get("/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_console_nets_page_manages_role_members(admin_client, spotter):  # noqa: F811
    page = admin_client.get("/config/nets/").content.decode()
    assert "No one has the role yet" in page
    response = admin_client.post("/config/nets/role/", {"who": "kd4pat"})
    assert response["Location"] == "/config/nets/#role"
    assert spotter.groups.filter(name="net_control").exists()
    page = admin_client.get("/config/nets/").content.decode()
    assert "KD4PAT" in page and f"/config/accounts/{spotter.pk}/net-control/" in page
    admin_client.post("/config/nets/role/", {"who": "nobody"})
    response = admin_client.post(
        f"/config/accounts/{spotter.pk}/net-control/", {"on": "0", "back": "nets"}
    )
    assert response["Location"] == "/config/nets/#role"
    assert not spotter.groups.filter(name="net_control").exists()
