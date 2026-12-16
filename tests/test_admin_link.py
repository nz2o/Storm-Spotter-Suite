"""The main site's user menu links to the admin panel for people who can use it
(owner request 2026-12-16)."""

import pytest
from django.contrib.auth.models import Group

from .test_nets import person

pytestmark = pytest.mark.django_db


def test_admin_panel_link_for_administrators_only(client, settings):
    settings.ADMIN_BASE_URL = "https://admin.example.org"
    sam = person("sam", "KD4SAM")
    client.force_login(sam)
    assert "Admin panel" not in client.get("/accounts/profile/").content.decode()
    boss = person("boss", "K4BOS")
    boss.groups.add(Group.objects.get(name="administrator"))
    boss.is_staff = True
    boss.save()
    client.force_login(boss)
    page = client.get("/accounts/profile/").content.decode()
    assert 'href="https://admin.example.org/config/"' in page and "Admin panel" in page
    settings.ADMIN_BASE_URL = ""  # not set: no link
    assert "Admin panel" not in client.get("/accounts/profile/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
def test_no_admin_panel_link_on_the_admin_panel(admin_client, settings):
    settings.ADMIN_BASE_URL = "https://admin.example.org"
    settings.SERVICE_ROLE = "admin"
    assert "⚙️ Admin panel" not in admin_client.get("/config/accounts/").content.decode()
