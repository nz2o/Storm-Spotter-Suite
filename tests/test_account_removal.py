"""Removing accounts (FR-102 under 13, FR-109) and user record attribution (FR-65)."""

from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.gis.geos import Point
from django.utils import timezone

from apps.accounts import policies, removal
from apps.accounts.forms import AddPersonForm
from apps.accounts.models import (
    LoginEvent,
    PolicyAcceptance,
    User,
    UserPhone,
    UserRemoval,
)
from apps.reports.models import HazardType, SpotterReport
from apps.slack import relay
from apps.slack.delivery import DeliveryError
from apps.slack.models import RelayStream, SlackPost

pytestmark = pytest.mark.django_db
PASSWORD = "a-Long-test-passphrase-42"  # noqa: S105


class DeletingBot:
    def __init__(self, fail=()):
        self.deleted, self.fail = [], set(fail)

    def delete(self, channel, ts):
        if ts in self.fail:
            raise DeliveryError("Slack API error: cant_delete_message")
        self.deleted.append((channel, ts))


@pytest.fixture
def boss():
    return User.objects.create_superuser("boss", "boss@example.org", PASSWORD)


@pytest.fixture
def kid():
    policies.sync_policies()
    user = User.objects.create_user(
        "kid",
        "kid@example.org",
        PASSWORD,
        first_name="Young",
        last_name="Person",
        callsign="KK4KID",
        emergency_contact_name="Parent",
        emergency_contact_phone="+12055550000",
    )
    UserPhone.objects.create(user=user, number="+12055551234", is_primary=True, created_by=user)
    EmailAddress.objects.create(user=user, email="kid@example.org", verified=True, primary=True)
    SocialAccount.objects.create(user=user, provider="google", uid="g-123")
    policies.record_acceptances(user, policies.current_documents(), None)
    now = timezone.now()
    LoginEvent.objects.create(
        occurred_at=now,
        user=user,
        event_type="login",
        auth_method="password",
        attempted_identifier="kid@example.org",
        ip_address="203.0.113.9",
    )
    LoginEvent.objects.create(
        occurred_at=now,
        user=None,
        event_type="login_failed",
        auth_method="password",
        attempted_identifier="KID@example.org",
        ip_address="203.0.113.9",
    )
    return user


def add_report(user):
    report = SpotterReport.objects.create(
        hazard=HazardType.objects.get(code="hail"),
        location=Point(-86.8, 33.5, srid=4326),
        location_source="device",
        observed_at=timezone.now() - timedelta(minutes=5),
        reporter_callsign=user.callsign or "",
        reporter_name=user.get_full_name(),
        notes="near my school",
        submitted_by=user,
        created_by=user,
        modified_by=user,
        moderation_status="published",
    )
    stream = RelayStream.objects.get(code="spotter")
    for method, ts in (("bot", f"17644.{report.pk:06d}"), ("webhook", "")):
        SlackPost.objects.create(
            posted_at=timezone.now(),
            stream=stream,
            delivery_method=method,
            action="new",
            spotter_report=report,
            channel_id="C0SPOT" if ts else "",
            ts=ts,
            succeeded=True,
        )
    return report


@pytest.fixture
def bot(monkeypatch):
    fake = DeletingBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    from apps.core.crypto import encrypt
    from apps.slack.models import SlackConfig

    SlackConfig.objects.filter(id=1).update(bot_token_encrypted=encrypt("xoxb-test"))
    return fake


def test_under_13_deletes_everything(kid, boss, bot):
    report = add_report(kid)
    other = User.objects.create_user("other", "o@example.org", PASSWORD)
    other.created_by = kid  # some other record pointing at the child is cleared, not deleted
    other.save()
    kid_id = kid.pk

    done = removal.remove_user(kid, boss, "under_13", "anonymize", note="Parent emailed us")

    assert done.mode == "delete"  # under 13 always deletes
    assert not User.objects.filter(pk=kid_id).exists()
    assert not SpotterReport.objects.filter(pk=report.pk).exists()
    assert not SlackPost.objects.filter(spotter_report_id=report.pk).exists()
    assert not UserPhone.objects.filter(user_id=kid_id).exists()
    assert not EmailAddress.objects.filter(email__iexact="kid@example.org").exists()
    assert not SocialAccount.objects.filter(uid="g-123").exists()
    assert not PolicyAcceptance.objects.filter(user_id=kid_id).exists()
    assert not LoginEvent.objects.filter(attempted_identifier__iexact="kid@example.org").exists()
    other.refresh_from_db()
    assert other.created_by is None
    assert bot.deleted == [("C0SPOT", f"17644.{report.pk:06d}")]
    assert (done.reports_deleted, done.slack_deleted, done.slack_left) == (1, 1, 1)
    # The log keeps nothing about the person.
    row = UserRemoval.objects.get()
    assert row.former_user_id == kid_id and row.removed_by == boss
    assert "kid" not in str(vars(row)).lower().replace("parent emailed us", "")


def test_slack_delete_failures_are_counted(kid, boss, monkeypatch):
    report = add_report(kid)
    fake = DeletingBot(fail={f"17644.{report.pk:06d}"})
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    from apps.core.crypto import encrypt
    from apps.slack.models import SlackConfig

    SlackConfig.objects.filter(id=1).update(bot_token_encrypted=encrypt("xoxb-test"))
    done = removal.remove_user(kid, boss, "under_13", "delete")
    assert (done.slack_deleted, done.slack_left) == (0, 2)


def test_other_reason_anonymize_keeps_reports(kid, boss, bot):
    report = add_report(kid)
    done = removal.remove_user(kid, boss, "other", "anonymize", note="Asked to leave")
    kid.refresh_from_db()
    assert kid.username == f"removed-{kid.pk}" and not kid.is_active
    assert (kid.first_name, kid.last_name, kid.email, kid.callsign) == ("", "", "", None)
    assert kid.emergency_contact_name == kid.emergency_contact_phone == ""
    assert not kid.has_usable_password()
    assert not kid.phones.exists() and not EmailAddress.objects.filter(user=kid).exists()
    assert not SocialAccount.objects.filter(user=kid).exists()
    report.refresh_from_db()
    assert report.reporter_name == "" and report.reporter_callsign == ""
    assert LoginEvent.objects.filter(user=kid).first().ip_address is None
    assert done.reports_anonymized == 1 and bot.deleted == []


def test_staff_and_self_cannot_be_removed(boss):
    with pytest.raises(removal.RemovalBlocked):
        removal.remove_user(boss, boss, "other", "delete", "x")
    staff = User.objects.create_user("staffer", "s@example.org", PASSWORD, is_staff=True)
    with pytest.raises(removal.RemovalBlocked, match="admin access"):
        removal.remove_user(staff, boss, "other", "delete", "x")


@pytest.mark.urls("spotter.urls_admin")
def test_admin_remove_page(client, kid, boss, bot):
    client.force_login(boss)
    url = f"/accounts/user/{kid.pk}/remove/"
    assert "Remove account…" in client.get(f"/accounts/user/{kid.pk}/change/").content.decode()
    page = client.get(url).content.decode()
    assert "Under 13 (COPPA)" in page and "Type <code>kid</code>" in page

    bad = client.post(url, {"reason": "under_13", "confirm": "nope"})
    assert "Type the username exactly" in bad.content.decode()
    assert User.objects.filter(pk=kid.pk).exists()

    response = client.post(url, {"reason": "under_13", "confirm": "kid"})
    assert response.status_code == 302
    assert not User.objects.filter(pk=kid.pk).exists()
    assert UserRemoval.objects.get().reason == "under_13"


@pytest.mark.urls("spotter.urls_admin")
def test_other_reason_needs_a_note(client, kid, boss):
    client.force_login(boss)
    url = f"/accounts/user/{kid.pk}/remove/"
    page = client.post(url, {"reason": "other", "mode": "delete", "confirm": "kid"})
    assert "Say why" in page.content.decode()
    assert User.objects.filter(pk=kid.pk).exists()


@pytest.mark.urls("spotter.urls_admin")
def test_generic_user_delete_is_off(client, kid, boss):
    client.force_login(boss)
    assert client.get(f"/accounts/user/{kid.pk}/delete/").status_code == 403


def test_user_attribution(boss, kid):
    form = AddPersonForm(
        data={
            "first_name": "New",
            "last_name": "Person",
            "email": "new@example.org",
            "phone_number": "205-555-0100",
        }
    )
    assert form.is_valid(), form.errors
    person = form.save(boss)
    assert person.created_by == boss and person.modified_by == boss

    from apps.accounts.approval import reject

    pending = User.objects.create_user("pend", "p@example.org", PASSWORD, approval_status="pending")
    reject(pending, boss, "Not local")
    pending.refresh_from_db()
    assert pending.modified_by == boss
