"""Config → Accounts roles, net frequency / QSY, radio IDs and the full report popup."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.contrib.gis.geos import Point

from apps.accounts import approval
from apps.nets import service
from apps.nets.models import Repeater
from apps.reports.models import CasualtyReport

from .test_nets import make_report, office, person, warning  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_geocode(monkeypatch):
    from apps.nets import tasks

    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: None)


# --- Roles on Config → Accounts --------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_admin_role_from_config(admin_client, admin_user):
    pat = person("pat", "KD4PAT")
    page = admin_client.get("/config/accounts/").content.decode()
    assert "People and roles" in page and f"/config/accounts/{pat.pk}/role/" in page
    admin_client.post(f"/config/accounts/{pat.pk}/role/", {"role": "administrator"})
    pat.refresh_from_db()
    assert pat.is_staff and approval.site_role(pat) == "administrator"
    admin_client.post(f"/config/accounts/{pat.pk}/role/", {"role": "standard"})
    pat.refresh_from_db()
    assert not pat.is_staff and approval.site_role(pat) == "standard"


def test_cannot_remove_own_or_last_administrator():
    boss = person("boss", "K4BOS")
    approval.set_site_role(boss, None, "administrator")
    with pytest.raises(approval.RoleError, match="own"):
        approval.set_site_role(boss, boss, "standard")
    with pytest.raises(approval.RoleError, match="last"):
        approval.set_site_role(boss, None, "standard")
    other = person("other", "K4OTH")
    approval.set_site_role(other, None, "administrator")
    approval.set_site_role(boss, other, "moderator")
    boss.refresh_from_db()
    assert not boss.is_staff and approval.site_role(boss) == "moderator"


@pytest.mark.urls("spotter.urls_admin")
def test_public_safety_role_from_config(admin_client):
    pat = person("pat", "KD4PAT")
    assert Group.objects.filter(name="public_safety").exists()
    admin_client.post(f"/config/accounts/{pat.pk}/public-safety/", {"on": "1"})
    assert pat.groups.filter(name="public_safety").exists()
    assert "Public safety" in admin_client.get("/config/accounts/").content.decode()
    admin_client.post(f"/config/accounts/{pat.pk}/public-safety/", {"on": "0"})
    assert not pat.groups.filter(name="public_safety").exists()


# --- Net frequency and QSY -------------------------------------------------------------------


def test_activation_marks_first_repeater_and_qsy_logs(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    w4shl = Repeater.objects.create(
        callsign="W4SHL",
        frequency_mhz=Decimal("146.8800"),
        offset_khz=-600,
        tone_type="ctcss",
        tone="88.5",
    )
    Repeater.objects.create(callsign="W4XYZ", frequency_mhz=Decimal("147.1200"), offset_khz=600)
    net = service.activate(ncs, "Net", [office], repeaters=[w4shl])
    assert net.frequency_repeater == w4shl
    assert net.log.filter(kind="frequency", text__contains="146.8800 MHz · W4SHL").exists()
    service.set_frequency(net, ncs, "147.12", qsy=True)
    net.refresh_from_db()
    assert net.frequency_repeater.callsign == "W4XYZ"
    entry = net.log.filter(kind="frequency").latest("id")
    assert (
        entry.text.startswith("QSY from 146.8800 MHz · W4SHL")
        and "147.1200 MHz · W4XYZ" in entry.text
    )
    assert entry.station_callsign == "K4NCS"
    service.set_frequency(net, ncs, "446.000 simplex")  # unknown callsign word: no repeater
    net.refresh_from_db()
    assert net.frequency_repeater is None and net.frequency_label == "446.0000 MHz"
    with pytest.raises(service.NetError, match="already"):
        service.set_frequency(net, ncs, "446.0")
    with pytest.raises(service.NetError):
        service.set_frequency(net, ncs, "abc")


def test_qsy_from_the_net_page(client, office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = service.activate(ncs, "Net", [office])
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "Mark frequency" in page and "not marked" in page
    client.post(
        f"/net/{net.pk}/act/frequency/", {"frequency": "146.94", "qsy": "0"}, HTTP_HX_REQUEST="true"
    )
    response = client.post(
        f"/net/{net.pk}/act/frequency/", {"frequency": "147.06", "qsy": "1"}, HTTP_HX_REQUEST="true"
    )
    body = response.content.decode()
    assert response["X-Net-Result"] == "ok" and "QSY from 146.9400 MHz to 147.0600 MHz" in body
    assert ">QSY</button>" in body


# --- Radio IDs on the profile ----------------------------------------------------------------


def test_profile_radio_ids():
    from apps.accounts.forms import ProfileForm

    pat = person("pat", "KD4PAT")
    data = {
        "first_name": "Pat",
        "last_name": "Op",
        "callsign": "KD4PAT",
        "gmrs_callsign": "WRAB123",
        "dmr_id": "3112345",
        "radio_id": "40417",
        "emergency_contact_name": "Lee",
        "emergency_contact_phone": "+12055550000",
        "time_zone": "",
    }
    form = ProfileForm(data, instance=pat)
    assert form.is_valid(), form.errors
    form.save()
    pat.refresh_from_db()
    assert (pat.dmr_id, pat.radio_id) == ("3112345", "40417")
    bad = ProfileForm({**data, "dmr_id": "31-2345"}, instance=pat)
    assert not bad.is_valid() and "dmr_id" in bad.errors


# --- The full report popup -------------------------------------------------------------------


def _report_with_casualties():
    sender = person("sender2", "KD4SND")
    sender.gmrs_callsign, sender.dmr_id, sender.radio_id = "WRAB123", "3112345", "40417"
    sender.save()
    report = make_report(
        submitted_by=sender,
        reporter_name="Sam Sender",
        reporter_callsign="KD4SND",
        notes="Hail covering the road",
        source="public",
        source_name="Neighbor Jo",
        source_phone="+12055551234",
    )
    CasualtyReport.objects.create(report=report, injuries=2, fatalities=0, notes="secret injury")
    return report


def test_detail_needs_approved_sign_in(client):
    report = _report_with_casualties()
    assert client.get(f"/reports/{report.public_id}/").status_code == 403


def test_detail_shows_everything_but_casualties_to_spotters(client):
    report = _report_with_casualties()
    viewer = person("viewer", "KD4VIE")
    client.force_login(viewer)
    page = client.get(f"/reports/{report.public_id}/").content.decode()
    for text in [
        "Sam Sender",
        "KD4SND",
        "WRAB123",
        "3112345",
        "40417",
        "Hail covering the road",
        "Neighbor Jo",
    ]:
        assert text in page, text
    assert "secret injury" not in page and "Injuries" not in page
    assert "+12055551234" not in page


@pytest.mark.parametrize("who", ["public_safety", "net_control", "acting_ncs"])
def test_detail_shows_casualties_to_net_control_and_public_safety(client, office, who):  # noqa: F811
    report = _report_with_casualties()
    viewer = person("viewer", "KD4VIE")
    if who == "acting_ncs":
        warning(office)
        service.activate(viewer, "Net", [office])
    else:
        viewer.groups.add(Group.objects.get(name=who))
    client.force_login(viewer)
    page = client.get(f"/reports/{report.public_id}/").content.decode()
    assert "Injuries and fatalities" in page and "secret injury" in page
    if who == "net_control":
        # The Net control role sees report phones only while a net is active (or for its
        # own nets; owner decision 2026-12-07).
        assert "+12055551234" not in page
        warning(office)
        service.activate(person("other", "K4OTH"), "Net", [office])
        page = client.get(f"/reports/{report.public_id}/").content.decode()
    assert "+12055551234" in page


def test_map_data_has_reporter_only_for_approved(client):
    report = _report_with_casualties()
    report.location = Point(-86.81, 33.52, srid=4326)
    report.save()
    anon = client.get("/map/data/").json()
    (feature,) = anon["reports"]["features"]
    assert "reporter" not in feature["properties"]
    assert "Sam Sender" not in str(anon)
    client.force_login(person("viewer", "KD4VIE"))
    data = client.get("/map/data/").json()
    (feature,) = data["reports"]["features"]
    assert feature["properties"]["reporter"] == {
        "name": "Sam Sender",
        "callsign": "KD4SND",
        "gmrs": "WRAB123",
        "dmr_id": "3112345",
        "radio_id": "40417",
    }
    assert "secret" not in str(data) and "+1205" not in str(data)
    home = client.get("/").content.decode()
    assert "reportDetailUrl" in home and "report-detail.js" in home
