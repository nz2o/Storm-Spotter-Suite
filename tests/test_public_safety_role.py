"""Public safety / EMA / NWS role: automatic grant by verified email domain (FR-80), the
report log and exports (FR-81), read-only (FR-82), and the sender's phone (FR-97)."""

import csv
import io
import json
from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.accounts import approval
from apps.accounts.models import User
from apps.nets import service
from apps.nets.models import DispositionReason
from apps.reports.models import CasualtyReport

from .test_nets import make_report, office, person, warning  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    from apps.nets import tasks
    from apps.slack import tasks as slack_tasks

    monkeypatch.setattr(tasks.locate_station, "delay", lambda pk: None)
    monkeypatch.setattr(slack_tasks.refresh_spotter_post, "delay", lambda *a, **k: None)


def is_ps(user):
    return user.groups.filter(name="public_safety").exists()


def pending(username, email, verified=True):
    user = User.objects.create_user(username, email, "x", approval_status=User.Approval.PENDING)
    EmailAddress.objects.create(user=user, email=email, verified=verified, primary=True)
    return user


# --- Domains ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "email, domains, match",
    [
        ("a@noaa.gov", [".gov"], True),
        ("a@BMX.NOAA.GOV", [".gov"], True),
        ("a@gov.example.com", [".gov"], False),
        ("a@ema.example.org", ["ema.example.org"], True),
        ("a@x.ema.example.org", ["ema.example.org"], True),
        ("a@notema.example.org", ["ema.example.org"], False),
        ("a@example.org", [], False),
    ],
)
def test_domain_matches(email, domains, match):
    assert approval.domain_matches(email, domains) is match


def test_normalize_domains():
    assert approval.normalize_domains(" .GOV \n@ema.example.org, junk, .gov\nbad domain") == [
        ".gov",
        "ema.example.org",
    ]


# --- Automatic grant -------------------------------------------------------------------------


def test_verified_gov_email_gets_role_but_still_waits_for_approval():
    user = pending("nws", "forecaster@noaa.gov")
    assert approval.auto_grant_public_safety(user)
    user.refresh_from_db()
    assert is_ps(user) and user.approval_status == User.Approval.PENDING


def test_unverified_or_other_domain_gets_nothing():
    assert not approval.auto_grant_public_safety(pending("a", "a@noaa.gov", verified=False))
    assert not approval.auto_grant_public_safety(pending("b", "b@example.org"))


def test_grant_and_approve_mode_and_custom_domain():
    approval.save_public_safety_auto("grant_approve", [".gov", "ema.example.org"], None)
    user = pending("ema", "chief@ema.example.org")
    assert approval.auto_grant_public_safety(user)
    user.refresh_from_db()
    assert is_ps(user) and user.approval_status == User.Approval.APPROVED
    assert "ema.example.org" in user.approval_note


def test_off_mode_does_nothing():
    approval.save_public_safety_auto("off", [".gov"], None)
    assert not approval.auto_grant_public_safety(pending("nws", "x@noaa.gov"))


def test_admin_approval_grants_role():
    user = pending("nws", "forecaster@noaa.gov")
    approval.approve(user, by=None)
    assert is_ps(user)


def test_email_confirmed_signal_grants_role():
    from allauth.account.signals import email_confirmed

    user = pending("nws", "forecaster@noaa.gov", verified=False)
    address = EmailAddress.objects.get(user=user)
    address.verified = True
    address.save()
    email_confirmed.send(sender=EmailAddress, request=None, email_address=address)
    assert is_ps(user)


def test_rejected_account_gets_nothing():
    user = pending("nws", "forecaster@noaa.gov")
    user.approval_status = User.Approval.REJECTED
    user.save()
    assert not approval.auto_grant_public_safety(user)


@pytest.mark.urls("spotter.urls_admin")
def test_config_saves_settings_and_flags_waiting_request(admin_client):
    pending("nws", "forecaster@noaa.gov")
    page = admin_client.get("/config/accounts/").content.decode()
    assert "Public safety role by email domain" in page and "Public safety · role given" in page
    admin_client.post(
        "/config/accounts/public-safety-auto/",
        {"mode": "grant_approve", "domains": ".gov\nema.example.org"},
    )
    assert approval.public_safety_auto() == {
        "mode": "grant_approve",
        "domains": [".gov", "ema.example.org"],
    }
    admin_client.post("/config/accounts/public-safety-auto/", {"mode": "nope", "domains": ""})
    assert approval.public_safety_auto()["mode"] == "grant_approve"


# --- Report log and exports (FR-81) ----------------------------------------------------------


def _row(net, report, by):
    from apps.nets.models import NetReport

    service.attach_report(net, report, by, added="manual")  # activation may have added it
    return NetReport.objects.get(net=net, report=report)


def _reports(office):  # noqa: F811
    sender = person("sender2", "KD4SND")
    relayed = make_report(submitted_by=sender, reporter_name="Sam Sender", notes="=cmd()")
    CasualtyReport.objects.create(report=relayed, injuries=2, fatalities=1, notes="driver hurt")
    rejected = make_report(reporter_name="Rex Rejected")
    old = make_report(reporter_name="Olga Old", observed_at=timezone.now() - timedelta(days=30))
    ncs = person("ncs", "K4NCS", role=True)
    warning(office)
    net = service.activate(ncs, "Net", [office])
    row = _row(net, relayed, ncs)
    service.disposition(net, ncs, row.pk, "relayed")
    row = _row(net, rejected, ncs)
    reason = DispositionReason.objects.filter(applies_to="rejected", is_active=True).first()
    service.disposition(net, ncs, row.pk, "rejected", reason=reason)
    return relayed, rejected, old


def _viewer(kind):
    viewer = person("viewer", "KD4VIE")
    if kind:
        viewer.groups.add(Group.objects.get(name=kind))
    return viewer


def test_log_is_for_public_safety_net_control_and_admins(client):
    assert client.get("/reports/log/").status_code == 302  # sign in
    client.force_login(_viewer(None))
    assert client.get("/reports/log/").status_code == 403
    assert client.get("/reports/log.csv").status_code == 403
    assert "Report log" not in client.get("/").content.decode()


@pytest.mark.parametrize("kind", ["public_safety", "net_control", "administrator"])
def test_log_lists_reports_with_dispositions_and_casualties(client, office, kind):  # noqa: F811
    relayed, rejected, old = _reports(office)
    client.force_login(_viewer(kind))
    assert "Report log" in client.get("/").content.decode()
    page = client.get("/reports/log/").content.decode()
    assert "Sam Sender" in page and "Relayed to NWS" in page and "driver hurt" in page
    assert "Rex Rejected" not in page and "Olga Old" not in page
    assert "+1205555" in page  # the sender's phone (FR-97)
    rej = client.get("/reports/log/?status=rejected").content.decode()
    assert "Rex Rejected" in rej and "Sam Sender" not in rej
    start = (timezone.now() - timedelta(days=40)).date().isoformat()
    assert "Olga Old" in client.get(f"/reports/log/?from={start}").content.decode()
    none = client.get(f"/reports/log/?from={start}&status=none").content.decode()
    assert "Olga Old" in none and "Sam Sender" not in none


def test_csv_and_geojson_exports(client, office):  # noqa: F811
    _reports(office)
    client.force_login(_viewer("public_safety"))
    r = client.get("/reports/log.csv?status=all")
    assert r["Content-Type"].startswith("text/csv")
    assert "attachment" in r["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(r.content.decode())))
    by_name = {row["Reporter"]: row for row in rows}
    sam = by_name["Sam Sender"]
    assert sam["Disposition"] == "Relayed to NWS" and sam["Disposition by"] == "K4NCS"
    assert (sam["Injuries"], sam["Fatalities"]) == ("2", "1")
    assert sam["Notes"] == "'=cmd()"  # not run as a spreadsheet formula
    assert sam["Phone"].startswith("+1205555")
    assert by_name["Rex Rejected"]["Disposition"] == "Rejected"
    g = json.loads(client.get("/reports/log.geojson").content)
    assert g["type"] == "FeatureCollection"
    names = {f["properties"]["reporter"] for f in g["features"]}
    assert "Sam Sender" in names and "Rex Rejected" not in names
    assert g["features"][0]["geometry"]["type"] == "Point"


# --- Read-only (FR-82) -----------------------------------------------------------------------


def test_public_safety_role_gives_no_net_control_or_admin(client, office):  # noqa: F811
    from apps.nets import access as net_access

    viewer = _viewer("public_safety")
    assert not net_access.has_role(viewer)
    assert not viewer.is_staff
    ncs = person("ncs", "K4NCS", role=True)
    warning(office)
    net = service.activate(ncs, "Net", [office])
    assert not net_access.can_operate(viewer, net)
    client.force_login(viewer)
    report = make_report()
    row = _row(net, report, ncs)
    r = client.post(f"/net/{net.pk}/act/disposition/", {"row": row.pk, "value": "relayed"})
    assert r.status_code == 403
    row.refresh_from_db()
    assert row.disposition == ""
