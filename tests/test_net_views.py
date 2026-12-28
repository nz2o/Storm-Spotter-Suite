"""Net control pages: start, the polling endpoint, actions and who may use them."""

from datetime import UTC

import pytest
from django.contrib.auth.models import Group

from apps.nets import service
from apps.nets.models import Net, NetType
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
    assert "Open the net" not in page and "watch or warning" in page
    warning(office)
    page = client.get("/net/").content.decode()
    assert "Open the net" in page and "Tornado Warning" in page
    weather = NetType.objects.get(code="weather").pk
    response = client.post(
        "/net/start/", {"name": "Severe net", "offices": ["BMX"], "net_type": weather}
    )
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


def test_queue_disposition(client, ncs, net):
    report = make_report()
    CasualtyReport.objects.create(report=report, injuries=2, notes="secret casualty note")
    row = service.attach_report(net, report)
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "NEW" in page and "Relayed to NWS" in page and "Reject…" in page and "Verify" not in page
    assert "secret casualty note" not in page and "injur" not in page.lower()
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
        "kind": "Mobile",
        "telemetry": "",
        "place": "",
        "located": "",
        "accuracy": None,
        "locatedAt": None,
        "age": "",
        "tracking": False,
        "via": "",
        "trailUrl": "",
        "photo": "",
        "self": "",
        "enRoute": "",
        "eta": None,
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
        "/config/nets/",
        {
            "start_rule": "role",
            "poll_seconds": "10",
            "recent_checkouts": "5",
            "id_minutes": "15",
            "gmrs_id_minutes": "15",
        },  # fmt: skip
    )
    from apps.nets import config

    assert config.get() == {
        "start_rule": "role",
        "poll_seconds": 10,
        "recent_checkouts": 5,
        "id_minutes": 15,
        "gmrs_id_minutes": 15,
        "notice_stream": "",
        "regulars_days": 90,
    }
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


def test_station_id_button_logs_and_restarts_countdown(client, ncs, net, spotter):  # noqa: F811
    from datetime import timedelta

    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    from zoneinfo import ZoneInfo

    central = ZoneInfo("America/Chicago")  # the site default zone (no zone on the profile)
    due = (net.activated_at + timedelta(minutes=10)).astimezone(central).isoformat()
    assert "✓ ID given" in page and f'data-due="{due}"' in page
    response = act(client, net, "station_id")
    assert response["X-Net-Result"] == "ok"
    entry = net.log.get(kind="station_id")
    assert entry.station_callsign == "K4NCS"
    assert (
        f'data-due="{(entry.at + timedelta(minutes=10)).astimezone(central).isoformat()}"'
        in response.content.decode()
    )
    client.force_login(spotter)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "net-id-due" in page and "✓ ID given" not in page
    assert act(client, net, "station_id").status_code == 403


def test_station_id_timer_can_be_turned_off(client, ncs, net):
    from apps.nets import config

    config.save(ncs, id_minutes=0)
    client.force_login(ncs)
    assert "net-id-due" not in client.get(f"/net/{net.pk}/").content.decode()


def test_times_in_profile_zone_else_site_default_never_z(client, ncs, net):
    from datetime import datetime

    from apps.reports import config as report_config

    net.log.update(at=datetime(2026, 7, 1, 18, 5, 9, tzinfo=UTC))
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    # No zone on the profile: the site default (Central), not UTC.
    assert "13:05:09 CDT" in page and "18:05:09Z" not in page
    assert 'data-tz="America/Chicago"' in page
    ncs.time_zone = "America/Denver"
    ncs.save(update_fields=["time_zone"])
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "12:05:09 MDT" in page and 'data-tz="America/Denver"' in page
    client.logout()
    report_config.save(report_config.get()["geocoders"], "America/New_York", None)
    assert 'data-tz="America/New_York"' in client.get("/").content.decode()


def test_refresh_countdowns_on_home(client, spotter):  # noqa: F811
    client.force_login(spotter)
    page = client.get("/").content.decode()
    assert 'data-countdown-for="alerts-list"' in page and 'data-countdown-for="recent-list"' in page
    assert "refresh-countdown.js" in page


def test_check_in_form_has_type_buttons_and_pin(client, ncs, net):
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert 'role="radiogroup"' in page and page.count('name="kind"') == 7
    assert (
        "Mobile + APRS" in page and "Mobile + SpotterNetwork" in page and "data-pin-checkin" in page
    )
    response = act(client, net, "check_in", callsign="kd4abc, n4xyz ma, w4qrs s", kind="fixed")
    assert response["X-Net-Result"] == "ok"
    kinds = {s.callsign: s.kind for s in net.stations.all()}
    assert kinds == {"KD4ABC": "fixed", "N4XYZ": "mobile_aprs", "W4QRS": "standby"}
    station = net.stations.get(callsign="KD4ABC")
    assert act(client, net, "status", station=station.pk, kind="mobile_sn")["X-Net-Result"] == "ok"
    station.refresh_from_db()
    assert (station.status, station.telemetry) == ("mobile", "spotter_network")
    act(client, net, "locate", station=station.pk, lat="33.4", lon="-86.8")
    station.refresh_from_db()
    assert station.location_source == "pinned" and round(station.location.y, 1) == 33.4


def test_admin_sees_casualties(client, admin_user):
    from apps.reports.models import CasualtyReport

    report = make_report()
    CasualtyReport.objects.create(report=report, injuries=3, notes="admin can read this")
    admin_user.approval_status = "approved"
    admin_user.save()
    client.force_login(admin_user)
    from apps.accounts import policies

    policies.sync_policies()
    policies.record_acceptances(admin_user, policies.current_documents(), None)
    page = client.get(f"/reports/{report.public_id}/").content.decode()
    assert "admin can read this" in page
