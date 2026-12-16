"""Profiles, per-field sharing and the spotter directory (FR-96), deactivation (FR-119/120)."""

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.accounts import deactivation, sharing
from apps.nets.models import NcsShift, Net, Station
from apps.reports import access

from .test_nets import make_report, office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def role(user, name):
    user.groups.add(Group.objects.get_or_create(name=name)[0])
    return user


def net(ncs, active=True):
    n = Net.objects.create(
        name="Test net", activated_at=timezone.now(), activated_by=ncs,
        status=Net.Status.ACTIVE if active else Net.Status.SECURED,
        secured_at=None if active else timezone.now(),
    )  # fmt: skip
    NcsShift.objects.create(
        net=n, user=ncs, callsign=ncs.callsign, how="activated", started_at=timezone.now(),
        ended_at=None if active else timezone.now(),
    )  # fmt: skip
    return n


def secure(n):
    n.status, n.secured_at = Net.Status.SECURED, timezone.now()
    n.save(update_fields=["status", "secured_at"])
    n.shifts.update(ended_at=timezone.now())


# --- sharing levels ------------------------------------------------------------------------


def test_defaults_share_radio_details_and_keep_contacts_for_officials():
    sam, viewer = person("sam", "KD4SAM"), person("vic", "KD4VIC")
    sam.gmrs_callsign, sam.dmr_id = "WRAB123", "3112345"
    sam.save()
    shown = sharing.visible(viewer, sam)
    assert shown == {"photo", "gmrs", "radio_ids", "training", "cwas"}
    data = sharing.profile(viewer, sam)
    assert data["gmrs"] == "WRAB123" and "phones" not in data and "email" not in data


def test_officials_see_everything_spotters_see_what_is_shared():
    sam = person("sam", "KD4SAM")
    sam.profile_sharing = {"gmrs": "officials", "phones": "spotters"}
    sam.save()
    spotter = person("vic", "KD4VIC")
    assert sharing.visible(spotter, sam) == {"photo", "phones", "radio_ids", "training", "cwas"}
    for group in ("moderator", "public_safety"):
        official = role(person(group, "K4" + group[:3].upper()), group)
        assert sharing.visible(official, sam) == set(sharing.DEFAULTS)


def test_private_profile_shows_spotters_only_name_and_callsign():
    sam = person("sam", "KD4SAM")
    sam.profile_public = False
    sam.save()
    data = sharing.profile(person("vic", "KD4VIC"), sam)
    assert data["limited"] and data["callsign"] == "KD4SAM" and not data["shown"]
    mod = role(person("mod", "K4MOD"), "moderator")
    assert sharing.visible(mod, sam) == set(sharing.DEFAULTS)


def test_not_signed_in_or_not_approved_sees_nothing(client):
    sam = person("sam", "KD4SAM")
    assert client.get(f"/people/{sam.pk}/").status_code == 302  # to sign in
    waiting = person("wait", "KD4WAT")
    waiting.approval_status = "pending"
    waiting.save()
    assert sharing.profile(waiting, sam) is None


# --- net control (owner decision 2026-12-07) ------------------------------------------------


def test_net_control_role_sees_official_fields_while_a_net_is_active(office):  # noqa: F811
    sam, nc = person("sam", "KD4SAM"), person("nc", "K4NC", role=True)
    other = person("oth", "K4OTH")
    assert not sharing.is_official(nc, sam)
    n = net(other)
    assert sharing.is_official(nc, sam)  # any active net
    secure(n)
    assert not sharing.is_official(nc, sam)


def test_net_control_role_keeps_access_for_people_in_nets_they_ran(office):  # noqa: F811
    sam, kim, nc = person("sam", "KD4SAM"), person("kim", "KD4KIM"), person("nc", "K4NC", True)
    ran = net(nc, active=False)
    Station.objects.create(net=ran, callsign="KD4SAM", user=sam, checked_in_at=timezone.now())
    assert sharing.is_official(nc, sam)
    assert not sharing.is_official(nc, kim)
    # A report in that net's queue counts too.
    from apps.nets.models import NetReport

    report = make_report(submitted_by=kim)
    NetReport.objects.create(net=ran, report=report, added="auto", added_at=timezone.now())
    assert sharing.is_official(nc, kim)
    # Someone else's net doesn't.
    other_nc = person("onc", "K4ONC", role=True)
    assert not sharing.is_official(other_nc, sam)


def test_acting_ncs_without_role_only_while_acting(office):  # noqa: F811
    sam, opener = person("sam", "KD4SAM"), person("opn", "K4OPN")
    n = net(opener)
    assert sharing.is_official(opener, sam)
    # Someone takes over: the opener loses it.
    n.shifts.update(ended_at=timezone.now())
    taker = person("tak", "K4TAK", role=True)
    NcsShift.objects.create(
        net=n, user=taker, callsign="K4TAK", how="took_over", started_at=timezone.now()
    )
    assert not sharing.is_official(opener, sam)
    secure(n)
    assert not sharing.is_official(opener, sam)


# --- reports respect sharing ----------------------------------------------------------------


def test_report_detail_hides_radio_ids_kept_for_officials(client):
    sam = person("sam", "KD4SAM")
    sam.gmrs_callsign, sam.dmr_id = "WRAB123", "3112345"
    sam.profile_sharing = {"gmrs": "officials", "radio_ids": "officials"}
    sam.save()
    report = make_report(submitted_by=sam)
    who = access.reporter(report, viewer=sharing.Viewer(person("vic", "KD4VIC")))
    assert who["gmrs"] == "" and who["dmr_id"] == "" and who["profile_id"] == sam.pk
    mod = role(person("mod", "K4MOD"), "moderator")
    assert access.reporter(report, viewer=sharing.Viewer(mod))["gmrs"] == "WRAB123"
    client.force_login(person("ann", "KD4ANN"))
    page = client.get(f"/reports/{report.public_id}/").content.decode()
    assert f"/people/{sam.pk}/" in page and "WRAB123" not in page


# --- pages ---------------------------------------------------------------------------------


def test_profile_page_and_directory(client):
    sam = person("sam", "KD4SAM")
    hidden = person("hid", "KD4HID")
    hidden.profile_public = False
    hidden.save()
    client.force_login(person("vic", "KD4VIC"))
    page = client.get(f"/people/{sam.pk}/").content.decode()
    assert "KD4SAM" in page and "+1205" not in page and "Lee" not in page
    listing = client.get("/people/").content.decode()
    assert "KD4SAM" in listing and "KD4HID" not in listing and "None" not in listing
    assert "KD4SAM" in client.get("/people/?q=kd4sam").content.decode()
    assert "KD4SAM" not in client.get("/people/?q=nobody").content.decode()


def test_profile_form_saves_sharing(client):
    from tests.test_accounts import _profile_post, make_user

    sam = make_user()
    client.force_login(sam)
    data = _profile_post(**{"s-share_" + k: "officials" for k in sharing.DEFAULTS})
    response = client.post("/accounts/profile/", data)
    assert response.status_code == 302
    sam.refresh_from_db()
    assert not sam.profile_public  # unticked
    assert set(sharing.levels(sam).values()) == {"officials"}


# --- deactivation (FR-119/120) --------------------------------------------------------------


def test_deactivate_own_account(client):
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    page = client.get("/accounts/deactivate/").content.decode()
    assert "can't sign in again" in page
    assert client.post("/accounts/deactivate/", {}).status_code == 200  # not confirmed
    sam.refresh_from_db()
    assert sam.is_active
    response = client.post("/accounts/deactivate/", {"confirm": "on"})
    assert "Your account is deactivated" in response.content.decode()
    sam.refresh_from_db()
    assert not sam.is_active and sam.is_deactivated
    assert not client.login(username="sam", password="x")  # can't sign back in


def test_staff_cannot_deactivate_themselves(client, admin_user):
    client.force_login(admin_user)
    client.post("/accounts/deactivate/", {"confirm": "on"})
    admin_user.refresh_from_db()
    assert admin_user.is_active and not admin_user.is_deactivated


def test_deactivated_contacts_hidden_from_all_but_administrators(admin_user):
    sam = person("sam", "KD4SAM")
    report = make_report(submitted_by=sam)
    deactivation.deactivate(sam, timezone.now())
    ps = role(person("ps", "K4PS"), "public_safety")
    data = sharing.profile(ps, sam)
    assert data["inactive"] and "phones" not in data and data["callsign"] == "KD4SAM"
    who = access.reporter(report, privileged=True, viewer=sharing.Viewer(ps))
    assert who["phones"] == [] and who["name"] and who["callsign"] == "KD4PAT"
    admin = sharing.Viewer(admin_user)
    assert access.reporter(report, privileged=True, viewer=admin)["phones"]
    assert sharing.profile(admin_user, sam)["phones"]


@pytest.mark.urls("spotter.urls_admin")
def test_admin_reactivates(admin_client):
    sam = person("sam", "KD4SAM")
    deactivation.deactivate(sam, timezone.now())
    page = admin_client.get("/config/accounts/").content.decode()
    assert "Deactivated accounts" in page and f"/config/accounts/{sam.pk}/reactivate/" in page
    admin_client.post(f"/config/accounts/{sam.pk}/reactivate/")
    sam.refresh_from_db()
    assert sam.is_active and not sam.is_deactivated


def test_deactivated_left_out_of_directory(client):
    sam = person("sam", "KD4SAM")
    deactivation.deactivate(sam, timezone.now())
    client.force_login(person("vic", "KD4VIC"))
    assert "KD4SAM" not in client.get("/people/").content.decode()
    page = client.get(f"/people/{sam.pk}/").content.decode()
    assert "deactivated" in page and "+1205" not in page


# --- report phones follow the same net control timing (owner decision 2026-12-07) ----------


def test_report_phones_for_net_control_only_during_or_from_their_nets(office):  # noqa: F811
    sam = person("sam", "KD4SAM")
    report = make_report(submitted_by=sam, source_phone="+12055559999")
    nc = person("nc", "K4NC", role=True)

    def phones(user):
        return access.reporter(report, privileged=True, viewer=sharing.Viewer(user))["phones"]

    assert phones(nc) == []  # no net, not one of theirs
    assert not sharing.Viewer(nc).report_phones(report)
    n = net(person("oth", "K4OTH"))
    assert phones(nc)  # a net is active
    secure(n)
    assert phones(nc) == []
    ran = net(nc, active=False)
    from apps.nets.models import NetReport

    NetReport.objects.create(net=ran, report=report, added="auto", added_at=timezone.now())
    assert phones(nc)  # in a net they ran
    # Public safety (FR-97) and moderators (they verify reports): always.
    assert phones(role(person("ps", "K4PS"), "public_safety"))
    assert phones(role(person("mod", "K4MOD"), "moderator"))


def test_report_log_blanks_phones_for_net_control_between_nets(office):  # noqa: F811
    from apps.reports import log

    sam = person("sam", "KD4SAM")
    report = make_report(submitted_by=sam, source_phone="+12055559999")
    nc = person("nc", "K4NC", role=True)
    row = log.row(log.reports(log.LogFilter.from_query({}, "UTC")).get(pk=report.pk), "UTC",
                  sharing.Viewer(nc))  # fmt: skip
    assert row["phone"] == "" and row["source_phone"] == ""
    net(person("oth", "K4OTH"))
    row = log.row(log.reports(log.LogFilter.from_query({}, "UTC")).get(pk=report.pk), "UTC",
                  sharing.Viewer(nc))  # fmt: skip
    assert row["phone"] and row["source_phone"] == "+12055559999"


def test_moderator_sees_phones_in_report_popup_but_not_casualties(client):
    sam = person("sam", "KD4SAM")
    report = make_report(submitted_by=sam)
    client.force_login(role(person("mod", "K4MOD"), "moderator"))
    page = client.get(f"/reports/{report.public_id}/").content.decode()
    assert sam.phones.first().number in page
    assert "Injuries and fatalities" not in page


def test_moderators_get_the_report_log_without_casualties(client):
    from apps.reports.models import CasualtyReport

    sam = person("sam", "KD4SAM")
    report = make_report(submitted_by=sam)
    CasualtyReport.objects.create(report=report, injuries=2, fatalities=0, notes="secret injury")
    client.force_login(role(person("mod", "K4MOD"), "moderator"))
    assert "Report log" in client.get("/").content.decode()
    page = client.get("/reports/log/").content.decode()
    assert "KD4PAT" in page and sam.phones.first().number in page
    assert "secret injury" not in page and "Injuries / fatalities</th>" not in page
    csv_text = client.get("/reports/log.csv").content.decode()
    assert "Injuries" not in csv_text.splitlines()[0] and "secret injury" not in csv_text
    geo = client.get("/reports/log.geojson").json()
    assert "injuries" not in geo["features"][0]["properties"]
    # Plain approved users still can't.
    client.force_login(person("vic", "KD4VIC"))
    assert client.get("/reports/log/").status_code == 403
