"""Download my data (FR-187) and the privacy contact (FR-188)."""

import io
import json
import zipfile
from datetime import timedelta

import pytest
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.accounts import export, privacy
from apps.accounts.models import LocationFix, SavedPlace, UserSuspension
from apps.api.models import SCOPES, ApiKey
from apps.reports.models import ReportEdit

from .test_nets import make_report, person

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fresh_cache():
    cache.clear()
    yield
    cache.clear()


def unzip(content):
    zf = zipfile.ZipFile(io.BytesIO(content))
    return zf, json.loads(zf.read("data.json"))


def test_export_has_my_records_and_not_others():
    me = person("pat", "KD4PAT")
    other = person("lee", "KD4LEE")
    admin = person("boss", "KD4BOS")
    report = make_report(submitted_by=me, moderated_by=admin, notes="Quarter hail")
    make_report(submitted_by=other, notes="Not mine")
    ReportEdit.objects.create(
        report=report, edited_by=me, changes={"notes": ["a", "b"]}, edited_at=timezone.now()
    )
    SavedPlace.objects.create(user=me, kind="home", location=Point(-86.8, 33.5, srid=4326))
    LocationFix.objects.create(user=me, at=timezone.now(), location=Point(-86.7, 33.4, srid=4326))

    zf, data = unzip(export.build(me))

    assert data["profile"][0]["username"] == "pat"
    assert data["profile"][0]["callsign"] == "KD4PAT"
    assert [r["notes"] for r in data["storm_reports"]] == ["Quarter hail"]
    assert data["storm_reports"][0]["submitted_by"] == "you"
    assert "moderated_by" not in data["storm_reports"][0]  # staff aren't named
    assert data["storm_reports"][0]["hazard"]  # related things by name
    assert data["report_edits"][0]["changes"] == {"notes": ["a", "b"]}
    assert data["home_and_work"][0]["location"]["type"] == "Point"
    assert len(data["location_history"]) == 1
    assert data["phones"]
    assert data["policies_agreed"]
    assert "README.txt" in zf.namelist()


def test_export_leaves_out_secrets_and_staff_notes():
    me = person("pat", "KD4PAT")
    admin = person("boss", "KD4BOS")
    me.approval_note = "Vouched for by the club"
    me.save()
    UserSuspension.objects.create(
        user=me, reason="Spamming the net", suspended_at=timezone.now() - timedelta(days=9),
        expires_at=timezone.now() - timedelta(days=2), suspended_by=admin,
    )  # fmt: skip
    ApiKey.objects.create(
        user=me, name="laptop", prefix="abcd", key_hash="SECRET-HASH", scopes=[next(iter(SCOPES))]
    )

    content = export.build(me)
    _, data = unzip(content)
    text = content.decode("latin-1")

    profile = data["profile"][0]
    assert "password" not in profile and "approval_note" not in profile
    assert data["suspensions"] and "reason" not in data["suspensions"][0]
    assert data["suspensions"][0]["suspended_at"]
    assert data["api_keys"][0]["name"] == "laptop" and "key_hash" not in data["api_keys"][0]
    for secret in ("SECRET-HASH", "Spamming the net", "Vouched for by the club", "pbkdf2"):
        assert secret not in text


def test_export_times_are_local_not_z(settings):
    me = person("pat", "KD4PAT")
    _, data = unzip(export.build(me))
    joined = data["profile"][0]["date_joined"]
    assert not joined.endswith("Z") and ("+" in joined[10:] or "-" in joined[10:])


def test_download_view_and_cooldown(client):
    me = person("pat", "KD4PAT")
    client.force_login(me)
    response = client.get(reverse("account_export"))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/zip"
    assert "attachment" in response["Content-Disposition"]
    assert response["Cache-Control"] == "no-store"
    unzip(response.content)

    again = client.get(reverse("account_export"))
    assert again.status_code == 302
    assert again["Location"].endswith("#my-data")


def test_download_needs_sign_in(client):
    response = client.get(reverse("account_export"))
    assert response.status_code == 302 and "login" in response["Location"]


def test_profile_shows_download_and_contact(client):
    me = person("pat", "KD4PAT")
    client.force_login(me)
    page = client.get(reverse("account_profile")).content.decode()
    assert "Download my data" in page
    assert "hasn&#x27;t named a contact yet" in page or "hasn't named a contact yet" in page

    privacy.save("Club privacy officer", "privacy@example.org")
    page = client.get(reverse("account_profile")).content.decode()
    assert "Club privacy officer" in page and "mailto:privacy@example.org" in page


def test_privacy_policy_page_shows_contact(client):
    privacy.save("Jane Smith", "jane@example.org")
    page = client.get(reverse("policy", args=["privacy-policy"])).content.decode()
    assert "Jane Smith" in page and "mailto:jane@example.org" in page
    other = client.get(reverse("policy", args=["disclaimer"])).content.decode()
    assert "jane@example.org" not in other


def test_readme_names_the_contact():
    me = person("pat", "KD4PAT")
    privacy.save("Jane Smith", "jane@example.org")
    zf, _ = unzip(export.build(me))
    assert "Jane Smith <jane@example.org>" in zf.read("README.txt").decode()


def test_contact_line():
    assert privacy.contact_line({"name": "", "email": ""}) == ""
    assert privacy.contact_line({"name": "A", "email": ""}) == "A"
    assert privacy.contact_line({"name": "", "email": "a@b.org"}) == "a@b.org"


@pytest.mark.urls("spotter.urls_admin")
def test_config_saves_privacy_contact(client):
    admin = person("boss", "KD4BOS")
    admin.is_staff = admin.is_superuser = True
    admin.save()
    client.force_login(admin)
    url = reverse("console:account-privacy")

    bad = client.post(url, {"name": "Jane", "email": ""})
    assert bad.status_code == 200 and privacy.contact()["name"] == ""

    ok = client.post(url, {"name": "Jane Smith", "email": "jane@example.org"})
    assert ok.status_code == 302 and ok["Location"].endswith("#privacy")
    assert privacy.contact() == {"name": "Jane Smith", "email": "jane@example.org"}

    page = client.get(reverse("console:accounts")).content.decode()
    assert "Privacy requests" in page and "jane@example.org" in page


@pytest.mark.urls("spotter.urls_admin")
def test_config_privacy_needs_staff(client):
    me = person("pat", "KD4PAT")
    client.force_login(me)
    client.post(reverse("console:account-privacy"), {"name": "X", "email": "x@example.org"})
    assert privacy.contact()["email"] == ""
