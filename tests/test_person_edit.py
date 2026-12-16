"""Administrators edit other people's profiles (owner request 2026-12-16)."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.accounts import avatars, sharing
from apps.accounts.models import Avatar, User, UserPhone

from .test_accounts import _profile_post
from .test_avatars import upload_file
from .test_nets import person

pytestmark = pytest.mark.django_db


def admin():
    boss = person("boss", "K4BOS")
    boss.groups.add(Group.objects.get(name="administrator"))
    return boss


def subject():
    return User.objects.create_user(
        "pat", "pat@example.org", "x", first_name="Pat", last_name="Op",
        approval_status=User.Approval.APPROVED,
    )  # fmt: skip


def test_only_administrators_can_edit(client):
    pat = subject()
    url = reverse("person-edit", args=[pat.pk])
    assert client.get(url).status_code == 302  # signed out: sign in first
    client.force_login(person("sam", "KD4SAM"))
    assert client.get(url).status_code == 404
    assert client.post(reverse("person-photo-edit", args=[pat.pk]),
                       {"choice": "none"}).status_code == 404  # fmt: skip
    mod = person("mod", "KD4MOD")
    mod.groups.add(Group.objects.get(name="moderator"))
    client.force_login(mod)
    assert client.get(url).status_code == 404


def test_admin_edits_details_phones_and_sharing(client):
    boss, pat = admin(), subject()
    client.force_login(boss)
    url = reverse("person-edit", args=[pat.pk])
    page = client.get(url).content.decode()
    assert "Edit Pat Op" in page and "editing someone else" in page
    data = _profile_post(**{"p-first_name": "Patricia", "p-callsign": "kd4pat",
                            "s-share_email": "spotters"})  # fmt: skip
    resp = client.post(url, data)
    assert resp.status_code == 302 and resp["Location"] == url
    pat.refresh_from_db()
    assert pat.first_name == "Patricia" and pat.callsign == "KD4PAT"
    assert pat.modified_by == boss
    assert UserPhone.objects.filter(user=pat, number="+12055551234", is_primary=True).exists()
    assert sharing.levels(pat)["email"] == "spotters"
    # Validation as on the person's own profile: a callsign already taken.
    bad = client.post(url, _profile_post(**{"p-callsign": "K4BOS"}))
    assert bad.status_code == 200 and "K4BOS" in bad.content.decode()
    # Their own: back to the Profile page.
    assert client.get(reverse("person-edit", args=[boss.pk]))["Location"] == reverse(
        "account_profile"
    )


def test_admin_changes_and_removes_photos(client):
    boss, pat = admin(), subject()
    client.force_login(boss)
    url = reverse("person-photo-edit", args=[pat.pk])
    resp = client.post(url, {"action": "upload", "photo": upload_file()})
    assert resp["Location"].endswith(f"/people/{pat.pk}/edit/#photo")
    assert avatars.pick(pat).source == "upload"
    avatars._put(pat, "slack", upload_file().read(), "https://example.org/a.png")
    page = client.get(reverse("person-edit", args=[pat.pk])).content.decode()
    assert "Remove their Slack copy" in page
    client.post(url, {"action": "remove", "source": "slack"})
    assert list(Avatar.objects.filter(user=pat).values_list("source", flat=True)) == ["upload"]
    client.post(url, {"choice": "none"})
    pat.refresh_from_db()
    assert pat.avatar_choice == "none"


def test_edit_links(client):
    boss, pat = admin(), subject()
    client.force_login(boss)
    page = client.get(reverse("person", args=[pat.pk])).content.decode()
    assert f"/people/{pat.pk}/edit/" in page
    assert "Edit profile" not in client.get(reverse("person", args=[boss.pk])).content.decode()
    client.force_login(person("sam", "KD4SAM"))
    assert "Edit profile" not in client.get(reverse("person", args=[pat.pk])).content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_config_accounts_links_names_to_edit(admin_client):
    pat = subject()
    page = admin_client.get("/config/accounts/").content.decode()
    assert f"/people/{pat.pk}/edit/" in page
