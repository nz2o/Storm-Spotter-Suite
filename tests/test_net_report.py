"""After-action report for a net (FR-18, FR-71): page, text and CSV."""

import pytest
from django.utils.html import strip_tags

from apps.nets import service
from apps.reports.models import CasualtyReport

from .test_nets import make_report, office, person, start  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture
def ran(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    net = start(ncs, office)
    service.check_in(net, ncs, "KD4ABC", kind="mobile", location_text="Pelham")
    service.check_in(net, ncs, "N4XYZ")
    service.add_note(net, ncs, "KD4ABC", "Hail starting in Pelham")
    service.add_note(net, ncs, "N4XYZ", "Shelter open at the school", traffic=True, to="W4EOC")
    row = service.attach_report(net, make_report())
    CasualtyReport.objects.create(report=row.report, injuries=2, fatalities=0)
    service.disposition(net, ncs, row.pk, "relayed")
    service.attach_report(net, make_report(location_text="Alabaster"))
    service.secure(net, ncs)
    net.refresh_from_db()
    return net, ncs


def test_report_page_for_net_control(client, ran):
    net, ncs = ran
    client.force_login(ncs)
    page = client.get(f"/net/{net.pk}/report/").content.decode()
    assert "Net report" in page and "Test net" in page
    assert "KD4ABC" in page and "N4XYZ" in page and "Pelham" in page
    assert "Shelter open at the school" in page and "W4EOC" in page
    assert "Relayed to NWS" in page and "Not dispositioned" in page and "Alabaster" in page
    words = " ".join(strip_tags(page).split())
    assert "2 storm reports: 1 relayed to NWS" in words and "2 stations" in words
    assert "Injuries / fatalities" in page and "2 / 0" in page
    assert "Print / Save as PDF" in page
    assert f"/net/{net.pk}/report/" in client.get(f"/net/{net.pk}/").content.decode()
    assert f"/net/{net.pk}/report/" in client.get("/net/").content.decode()  # past nets


def test_injuries_hidden_from_other_viewers(client, ran):
    net, _ = ran
    client.force_login(person("viewer", "KD4VW"))
    page = client.get(f"/net/{net.pk}/report/").content.decode()
    assert "KD4ABC" in page and "Injuries" not in page and "2 / 0" not in page
    text = client.get(f"/net/{net.pk}/report.txt").content.decode()
    assert "Injuries" not in text


def test_text_and_csv(client, ran):
    net, ncs = ran
    client.force_login(ncs)
    response = client.get(f"/net/{net.pk}/report.txt")
    assert response["Content-Disposition"].startswith(f'attachment; filename="net-{net.pk}-')
    text = response.content.decode()
    assert text.startswith("NET REPORT: Test net")
    assert "Stations: 2" in text and "relayed to NWS 1" in text
    assert "N4XYZ -> W4EOC: Shelter open at the school" in text
    assert "Injuries 2, fatalities 0" in text
    response = client.get(f"/net/{net.pk}/report.csv")
    assert response["Content-Type"].startswith("text/csv")
    body = response.content.decode("utf-8-sig").splitlines()
    assert body[0] == "time,zone,kind,station,to,text,place,report,by"
    assert any("Traffic,N4XYZ,W4EOC,Shelter open at the school" in line for line in body)
    assert client.get(f"/net/{net.pk}/report.pdf").status_code == 404


def test_signed_out_and_unapproved_kept_out(client, ran):
    net, _ = ran
    assert client.get(f"/net/{net.pk}/report/").status_code == 302
    pending = person("pend", "KD4PN")
    pending.approval_status = "pending"
    pending.save(update_fields=["approval_status"])
    client.force_login(pending)
    response = client.get(f"/net/{net.pk}/report.csv")
    assert response.status_code == 302 and "pending" in response["Location"]


def test_times_carry_the_date_across_midnight(client, ran):
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    net, ncs = ran
    net.activated_at -= timedelta(days=1)
    net.save(update_fields=["activated_at"])
    client.force_login(ncs)
    text = client.get(f"/net/{net.pk}/report.txt").content.decode()
    day = net.secured_at.astimezone(ZoneInfo("America/Chicago"))
    assert f"{day:%m-%d} " in text.split("STATIONS")[1]
    assert "Length: 24 h" in text
