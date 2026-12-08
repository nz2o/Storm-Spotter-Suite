"""Suspensions and bans (FR-109; owner decisions 2026-12-07)."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.utils import timezone

from apps.accounts import approval, deactivation
from apps.accounts import suspension as susp
from apps.accounts.models import UserSuspension

from .test_nets import person

pytestmark = pytest.mark.django_db


def role(user, name):
    user.groups.add(Group.objects.get_or_create(name=name)[0])
    return user


@pytest.fixture
def notices(monkeypatch):
    sent = []
    monkeypatch.setattr(approval, "post_admin_notice", lambda text, path="": sent.append(text))
    return sent


@pytest.fixture
def people():
    boss = role(person("boss", "K4BOS"), "administrator")
    mod = role(person("mod", "K4MOD"), "moderator")
    sam = person("sam", "KD4SAM")
    return boss, mod, sam


def test_moderator_suspends_up_to_48_hours_then_it_comes_back(people, notices):
    boss, mod, sam = people
    now = timezone.now()
    with pytest.raises(susp.SuspendError, match="48 hours"):
        susp.suspend(sam, mod, "spam", expires_at=now + timedelta(hours=49), now=now)
    with pytest.raises(susp.SuspendError, match="48 hours"):
        susp.suspend(sam, mod, "spam", expires_at=None, now=now)
    with pytest.raises(susp.SuspendError, match="ban"):
        susp.suspend(sam, mod, "spam", kind="ban", expires_at=now + timedelta(hours=1), now=now)
    with pytest.raises(susp.SuspendError, match="reason"):
        susp.suspend(sam, mod, " ", expires_at=now + timedelta(hours=1), now=now)
    susp.suspend(sam, mod, "spam", expires_at=now + timedelta(hours=48), now=now)
    sam.refresh_from_db()
    assert not sam.is_active
    assert susp.lift_expired(now + timedelta(hours=47)) == 0
    assert susp.lift_expired(now + timedelta(hours=48, seconds=1)) == 1
    sam.refresh_from_db()
    assert sam.is_active
    row = UserSuspension.objects.get(user=sam)
    assert row.lifted_at and row.lifted_by is None  # ran out on its own


def test_every_suspension_notifies_admins(
    people, notices, settings, django_capture_on_commit_callbacks
):
    boss, mod, sam = people
    settings.EMAIL_HOST = "smtp.example.org"
    with django_capture_on_commit_callbacks(execute=True):
        susp.suspend(sam, mod, "harassment", expires_at=timezone.now() + timedelta(hours=6))
    assert len(notices) == 1 and "Sam Op (KD4SAM) was suspended" in notices[0]
    assert "harassment" in notices[0] and "(moderator)" in notices[0]
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["boss@example.org"]
    with django_capture_on_commit_callbacks(execute=True):
        susp.suspend(sam, boss, "repeat", kind="ban")
    assert "banned / locked with no end" in notices[1] and "(administrator)" in notices[1]


def test_moderators_cannot_touch_admins_or_moderators(people):
    boss, mod, sam = people
    other_mod = role(person("mod2", "K4MDB"), "moderator")
    until = timezone.now() + timedelta(hours=1)
    with pytest.raises(susp.SuspendError, match="administrators"):
        susp.suspend(boss, mod, "x", expires_at=until)
    with pytest.raises(susp.SuspendError, match="moderator"):
        susp.suspend(other_mod, mod, "x", expires_at=until)
    with pytest.raises(susp.SuspendError, match="own"):
        susp.suspend(mod, mod, "x", expires_at=until)


def test_admins_suspend_moderators_and_ban_with_or_without_end(people):
    boss, mod, sam = people
    susp.suspend(mod, boss, "cooling off", expires_at=timezone.now() + timedelta(days=7))
    mod.refresh_from_db()
    assert not mod.is_active
    ban = susp.suspend(sam, boss, "fraud", kind="ban")
    assert ban.expires_at is None
    timed = susp.suspend(
        sam, boss, "fraud", kind="ban", expires_at=timezone.now() + timedelta(days=30)
    )
    ban.refresh_from_db()
    assert ban.lifted_at and timed.expires_at  # the new one replaced the old
    assert UserSuspension.objects.filter(user=sam, lifted_at__isnull=True).count() == 1


def test_moderator_cannot_override_or_lift_admin_action(people):
    boss, mod, sam = people
    ban = susp.suspend(sam, boss, "fraud", kind="ban")
    with pytest.raises(susp.SuspendError, match="administrator"):
        susp.suspend(sam, mod, "x", expires_at=timezone.now() + timedelta(hours=1))
    with pytest.raises(susp.SuspendError, match="administrator"):
        susp.lift(ban, mod)
    susp.lift(ban, boss)
    sam.refresh_from_db()
    assert sam.is_active


def test_lifting_does_not_undo_self_deactivation(people):
    boss, mod, sam = people
    deactivation.deactivate(sam, timezone.now())
    row = susp.suspend(sam, boss, "x", expires_at=timezone.now() + timedelta(hours=1))
    susp.lift(row, boss)
    sam.refresh_from_db()
    assert not sam.is_active and sam.is_deactivated
    # And reactivating doesn't undo an open suspension.
    susp.suspend(sam, boss, "x")
    deactivation.reactivate(sam, boss)
    sam.refresh_from_db()
    assert not sam.is_active and not sam.is_deactivated


def test_profile_page_suspend_and_lift(client, people, notices):
    boss, mod, sam = people
    client.force_login(mod)
    page = client.get(f"/people/{sam.pk}/").content.decode()
    assert "Account standing" in page and "48 hours" in page and "Ban / lock" not in page
    assert "Until a date" not in page
    client.post(f"/people/{sam.pk}/suspend/", {"duration": "6h", "reason": "spam"})
    row = UserSuspension.objects.get(user=sam, lifted_at__isnull=True)
    assert timedelta(hours=5, minutes=59) < row.expires_at - row.suspended_at <= timedelta(hours=6)
    # Moderators can't sneak in a longer one.
    response = client.post(f"/people/{sam.pk}/suspend/", {"duration": "7d", "reason": "spam"})
    assert UserSuspension.objects.filter(user=sam).count() == 1
    assert response.status_code == 302
    # The suspended person's page is still reachable for moderators, and they can lift.
    page = client.get(f"/people/{sam.pk}/").content.decode()
    assert "Lift now" in page and "spam" in page
    client.post(f"/people/{sam.pk}/lift/")
    sam.refresh_from_db()
    assert sam.is_active
    # Admin page shows the other choices.
    client.force_login(boss)
    page = client.get(f"/people/{sam.pk}/").content.decode()
    assert "Ban / lock" in page and "Until a date" in page and "No end" in page
    ban = {"kind": "ban", "duration": "date", "until": "2099-01-01T12:00", "reason": "x"}
    client.post(f"/people/{sam.pk}/suspend/", ban)
    row = UserSuspension.objects.get(user=sam, lifted_at__isnull=True)
    assert row.kind == "ban" and row.expires_at.year == 2099


def test_plain_user_cannot_suspend(client, people):
    boss, mod, sam = people
    client.force_login(person("vic", "KD4VIC"))
    assert "Account standing" not in client.get(f"/people/{sam.pk}/").content.decode()
    assert (
        client.post(f"/people/{sam.pk}/suspend/", {"duration": "1h", "reason": "x"}).status_code
        == 404
    )
    sam.refresh_from_db()
    assert sam.is_active


def test_moderation_page_lists_suspensions(client, people, notices):
    boss, mod, sam = people
    susp.suspend(sam, mod, "spam", expires_at=timezone.now() + timedelta(hours=1))
    client.force_login(mod)
    page = client.get("/moderation/").content.decode()
    assert "Suspended accounts" in page and "spam" in page and "Lift" in page


@pytest.mark.urls("spotter.urls_admin")
def test_config_accounts_lists_and_lifts(admin_client, people, notices):
    boss, mod, sam = people
    row = susp.suspend(sam, boss, "fraud", kind="ban")
    page = admin_client.get("/config/accounts/").content.decode()
    assert "Suspended and banned" in page and "fraud" in page
    admin_client.post(f"/config/accounts/suspension/{row.pk}/lift/")
    sam.refresh_from_db()
    assert sam.is_active
