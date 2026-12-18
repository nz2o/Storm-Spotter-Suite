"""User activity (FR-69) and net statistics (FR-70), with CSV exports (FR-75)."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.accounts.models import LoginEvent, User
from apps.nets import service
from apps.nets.models import DispositionReason, Repeater
from apps.stats import activity, nets
from apps.stats.period import Period

from .test_nets import make_report, no_geocode, office, person, start  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


def period(days=7):
    return Period.from_query({}, "America/Chicago") if days is None else Period.from_query(
        {"from": (timezone.localdate() - timedelta(days=days)).isoformat(),
         "to": (timezone.localdate() + timedelta(days=1)).isoformat()},
        "America/Chicago",
    )  # fmt: skip


@pytest.fixture
def season(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    rpt = Repeater.objects.create(callsign="W4SHL", frequency_mhz=Decimal("146.8800"))
    net = service.activate(ncs, "County net", [office], repeaters=[rpt])
    sender = User.objects.create_user("sender", first_name="Sam", last_name="Sender",
                                      callsign="KD4SAM")  # fmt: skip
    relayed = service.attach_report(net, make_report(submitted_by=sender))
    service.disposition(net, ncs, relayed.pk, "relayed")
    not_relayed = service.attach_report(net, make_report(submitted_by=sender))
    other = DispositionReason.objects.get(code="other")
    service.disposition(net, ncs, not_relayed.pk, "not_relayed", reason=other, note="Unsure")
    make_report(submitted_by=sender, rejected_at=timezone.now(), rejected_reason="False report")
    make_report(submitted_by=sender, is_test=True, test_of="hail")  # left out
    service.check_in(net, ncs, "KD4SAM")
    service.check_in(net, ncs, "N4XYZ")
    service.check_in(net, ncs, "n4xyz")  # same station again: one unique
    now = timezone.now()
    LoginEvent.objects.create(occurred_at=now - timedelta(hours=3), user=sender,
                              event_type="login", auth_method="password")  # fmt: skip
    LoginEvent.objects.create(occurred_at=now - timedelta(hours=1), user=sender,
                              event_type="logout", auth_method="password")  # fmt: skip
    LoginEvent.objects.create(
        occurred_at=now - timedelta(minutes=30),
        user=sender,
        event_type="login",
        auth_method="password",
    )  # never signed out
    service.secure(net, ncs)
    return net, ncs, sender, rpt


def test_user_activity_rows(season):
    _, ncs, sender, _ = season
    rows = {r["user"]: r for r in activity.rows(period())}
    sam = rows[sender]
    assert (sam["sent"], sam["relayed"], sam["not_relayed"], sam["rejected"]) == (3, 1, 1, 1)
    assert sam["relay_rate"] == 50 and sam["rejected_rate"] == 33
    assert sam["nets"] == 1 and sam["logins"] == 2
    assert sam["signed_in_hours"] == 2.0  # only the session signed out of
    assert sam["days_active"] >= 1 and sam["last_login"] is not None
    assert rows[ncs]["ncs_hours"] >= 0 and rows[ncs]["sent"] == 0
    totals = activity.totals(list(rows.values()))
    assert totals["sent"] == 3 and totals["relay_rate"] == 50


def test_net_rows_and_summary(season):
    net, _, _, rpt = season
    (row,) = nets.rows(period())
    assert row["net"] == net and not row["open"] and row["ncs"] == ["K4NCS"]
    assert row["checkins"] == 2 and row["stations"] == 2  # N4XYZ checked in once, updated
    assert row["repeaters"] == [rpt]
    assert (row["reports"], row["relayed"], row["not_relayed"]) == (2, 1, 1)
    summary = nets.summary([row], period())
    assert summary["nets"] == 1 and summary["relayed"] == 1
    assert summary["repeaters"][0]["repeater"] == rpt and summary["repeaters"][0]["nets"] == 1


def test_outside_the_range_is_left_out(season):
    old = Period.from_query({"from": "2020-01-01", "to": "2020-01-31"}, "America/Chicago")
    assert activity.rows(old) == [] and nets.rows(old) == []


def test_period_defaults_and_limits():
    p = Period.from_query({}, "America/Chicago")
    assert (p.end_date - p.start_date).days == 29
    p = Period.from_query({"from": "2026-12-31", "to": "2020-01-01"}, "America/Chicago")
    assert (p.end_date - p.start_date).days == 365  # swapped, and at most a year


def test_csv_exports_are_spreadsheet_safe(season):
    _, _, sender, _ = season
    sender.first_name = "=HYPERLINK(1)"
    sender.save()
    text = activity.to_csv(activity.rows(period()), period())
    assert text.splitlines()[0].startswith("Name,Callsign,Reports sent")
    assert "'=HYPERLINK(1) Sender" in text
    text = nets.to_csv(nets.rows(period()), period())
    assert "County net" in text and "W4SHL 146.8800" in text


def test_who_sees_what(client, season):
    net, ncs, sender, _ = season
    admin = person("boss", "K4BOS")
    admin.groups.add(Group.objects.get(name="administrator"))
    manager = person("mgr", "K4MGR")
    manager.groups.add(Group.objects.get(name="net_manager"))

    # Nets are public (owner request 2026-12-18); user activity isn't.
    assert client.get("/stats/nets/").status_code == 200
    assert client.get("/stats/activity/").status_code == 403
    client.force_login(person("plain", "KD4PLN"))  # an ordinary approved person
    assert client.get("/stats/activity/").status_code == 403
    page = client.get("/stats/nets/").content.decode()
    assert "County net" in page and ">User activity<" not in page

    client.force_login(manager)  # Net Managers hold Net control: user activity too
    assert client.get("/stats/").url == "/stats/activity/"
    assert client.get("/stats/activity/").status_code == 200
    page = client.get("/stats/nets/").content.decode()
    assert "County net" in page and "Repeaters used" in page and ">User activity<" in page
    assert 'href="/stats/"' in client.get("/").content.decode()  # the top bar link
    response = client.get("/stats/nets.csv")
    assert response["Content-Type"].startswith("text/csv")
    assert 'filename="nets-' in response["Content-Disposition"]

    client.force_login(admin)
    assert client.get("/stats/").url == "/stats/activity/"
    page = client.get("/stats/activity/").content.decode()
    assert "Sam Sender" in page and "KD4SAM" in page and ">Nets<" in page
    assert client.get("/stats/activity.csv").status_code == 200
