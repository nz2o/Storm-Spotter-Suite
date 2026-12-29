"""User accounts: signup gate, policies, profile, login events, presence, roles, suspension."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts import policies
from apps.accounts.forms import normalize_phone
from apps.accounts.models import (
    LoginEvent,
    PolicyAcceptance,
    PolicyDocument,
    User,
    UserOffice,
    UserPhone,
    UserSuspension,
)
from apps.alerts.models import Office

pytestmark = pytest.mark.django_db
PASSWORD = "a-Long-test-passphrase-42"  # noqa: S105


@pytest.fixture
def synced():
    policies.sync_policies()
    return policies.current_documents()


def make_user(username="spotter1", agreed=True, **extra):
    user = User.objects.create_user(
        username=username,
        email=f"{username}@example.org",
        password=PASSWORD,
        first_name="Pat",
        last_name="Spotter",
        **extra,
    )
    if agreed:
        policies.record_acceptances(user, policies.current_documents(), None)
    return user


def signup_data(**overrides):
    data = {
        "email": "new@example.org",
        "password1": PASSWORD,
        "password2": PASSWORD,
        "first_name": "Sam",
        "last_name": "Storm",
        "callsign": "kd4abc",
        "phone_number": "205-555-1234",
        "age_attested": "on",
    }
    for slug in policies.SLUGS:
        data[f"policy_{slug}"] = "on"
    for doc in policies.current_documents():
        if doc.slug == policies.PRIVACY:
            data["privacy_version"] = doc.version
    data.update(overrides)
    return data


# --- Policies --------------------------------------------------------------------------------


def test_sync_policies_versions_only_on_change(settings, tmp_path):
    settings.POLICY_DIR = tmp_path
    for slug in policies.SLUGS:
        (tmp_path / f"{slug}.md").write_text(f"# {slug.title()}\n\nText v1.\n")
    assert set(policies.sync_policies().values()) == {"created"}
    assert set(policies.sync_policies().values()) == {"unchanged"}

    (tmp_path / "disclaimer.md").write_text("# Disclaimer\n\nText v2.\n")
    results = policies.sync_policies()
    assert results["disclaimer"] == "created"
    assert results["privacy-policy"] == "unchanged"
    assert PolicyDocument.objects.filter(slug="disclaimer").count() == 2
    assert PolicyDocument.objects.filter(slug="disclaimer", is_current=True).count() == 1

    (tmp_path / "trademarks.md").unlink()
    assert policies.sync_policies()["trademarks"] == "missing"


def test_repo_policies_sync_with_titles(synced):
    assert [d.slug for d in synced] == policies.SLUGS
    assert {d.title for d in synced} >= {"Privacy Policy", "Code of Conduct"}


@pytest.mark.parametrize("urlconf", ["spotter.urls_public", "spotter.urls_admin"])
def test_footer_links(client, urlconf):
    with override_settings(ROOT_URLCONF=urlconf):
        page = client.get("/accounts/login/").content.decode()
        footer = page.split('<footer class="footer">')[1].split("</footer>")[0]
        for slug in ("privacy-policy", "disclaimer", "code-of-conduct"):
            assert f'href="/policies/{slug}/"' in footer
            popup = client.get(f"/policies/{slug}/?popup=1")
            assert b'<article class="panel policy">' in popup.content
        assert 'href="https://github.com/nz2o/Storm-Spotter-Suite"' in footer


def test_policy_page_renders_and_rewrites_links(client, synced):
    response = client.get("/policies/privacy-policy/")
    assert response.status_code == 200
    body = response.content.decode()
    assert "<h1>Privacy Policy</h1>" in body
    assert 'href="/policies/disclaimer/"' in body
    assert "../LICENSE" not in body  # non-policy repo links become plain text
    assert client.get("/policies/nope/").status_code == 404


# --- Signup ---------------------------------------------------------------------------------


def test_signup_page_shows_age_and_every_policy(client, synced):
    body = client.get("/accounts/signup/").content.decode()
    assert "13 years of age or older" in body
    for doc in synced:
        assert f'href="/policies/{doc.slug}/"' in body


def test_signup_requires_age_and_policies(client, synced):
    data = signup_data()
    del data["age_attested"]
    del data["policy_code-of-conduct"]
    response = client.post("/accounts/signup/", data)
    assert response.status_code == 200
    assert not User.objects.filter(email="new@example.org").exists()
    body = response.content.decode()
    assert "13 or older" in body
    assert "You must agree to continue." in body


def test_signup_records_acceptances_and_waits_for_approval(client, synced):
    response = client.post("/accounts/signup/", signup_data())
    assert response.status_code == 302
    user = User.objects.get(email="new@example.org")
    assert (user.first_name, user.last_name, user.callsign) == ("Sam", "Storm", "KD4ABC")
    assert user.age_attested_at is not None
    assert set(
        PolicyAcceptance.objects.filter(user=user).values_list("document__slug", flat=True)
    ) == set(policies.SLUGS)
    phone = UserPhone.objects.get(user=user)
    assert (phone.number, phone.is_primary) == ("+12055551234", True)
    # A request, not an account yet: no role, and only account pages until approved.
    assert user.approval_status == "pending"
    assert not user.groups.exists()
    response = client.get("/")
    assert response.status_code == 302 and response["Location"] == "/accounts/pending/"
    assert client.get("/accounts/pending/").status_code == 200


def test_signup_rejects_taken_callsign(client, synced):
    make_user(callsign="KD4ABC")
    response = client.post("/accounts/signup/", signup_data(callsign="kd4abc"))
    assert response.status_code == 200
    assert "already registered" in response.content.decode()


# --- Policy gate -----------------------------------------------------------------------------


def test_gate_sends_unagreed_user_to_agree_once(client, synced):
    user = make_user(agreed=False)
    client.force_login(user)
    response = client.get("/")
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/agree/")
    data = {f"policy_{slug}": "on" for slug in policies.SLUGS} | {"age_attested": "on"}
    data["privacy_version"] = next(d.version for d in synced if d.slug == policies.PRIVACY)
    response = client.post("/accounts/agree/?next=/", data | {"next": "/"})
    assert response.status_code == 302 and response["Location"] == "/"
    assert PolicyAcceptance.objects.filter(user=user).count() == len(policies.SLUGS)
    user.refresh_from_db()
    assert user.age_attested_at is not None
    assert client.get("/").status_code == 200


def test_gate_does_not_block_sign_out_or_policies(client, synced):
    client.force_login(make_user(agreed=False))
    assert client.get("/policies/disclaimer/").status_code == 200
    assert client.post("/accounts/logout/").status_code == 302


def test_gate_skipped_when_no_policies_exist(client):
    client.force_login(make_user(agreed=False))
    assert client.get("/").status_code == 200


def test_policy_change_does_not_regate(client, synced, settings, tmp_path):
    user = make_user()
    for slug in policies.SLUGS:
        (tmp_path / f"{slug}.md").write_text(f"# {slug}\n\nNew text.\n")
    settings.POLICY_DIR = tmp_path
    policies.sync_policies()
    client.force_login(user)
    assert client.get("/").status_code == 200


# --- Login events and presence -------------------------------------------------------------


def test_password_login_and_logout_are_logged(synced, settings):
    settings.TRUSTED_PROXY_COUNT = settings.ALLAUTH_TRUSTED_PROXY_COUNT = 1  # behind one proxy
    user = make_user()
    client = Client(HTTP_USER_AGENT="pytest-ua", REMOTE_ADDR="10.0.0.9")
    response = client.post(
        "/accounts/login/",
        {"login": user.email, "password": PASSWORD},
        HTTP_X_FORWARDED_FOR="1.2.3.4, 198.51.100.7",
    )
    assert response.status_code == 302
    event = LoginEvent.objects.get(user=user, event_type="login")
    assert event.auth_method == "password"
    assert event.ip_address == "198.51.100.7"  # the hop our proxy appended, not the client's
    assert event.user_agent == "pytest-ua"
    user.refresh_from_db()
    assert user.last_seen_at is not None

    client.post("/accounts/logout/")
    assert LoginEvent.objects.filter(user=user, event_type="logout").exists()


def test_failed_login_is_logged(client, synced):
    user = make_user()
    client.post("/accounts/login/", {"login": user.email, "password": "wrong"})
    client.post("/accounts/login/", {"login": "nobody@example.org", "password": "wrong"})
    failed = LoginEvent.objects.filter(event_type="login_failed").order_by("id")
    assert [(e.user_id, e.attempted_identifier) for e in failed] == [
        (user.pk, user.email),
        (None, "nobody@example.org"),
    ]


def test_username_login_works_for_bootstrap_admin(client):
    User.objects.create_superuser("root", "", PASSWORD)
    response = client.post("/accounts/login/", {"login": "root", "password": PASSWORD})
    assert response.status_code == 302


def test_last_seen_is_throttled(client):
    user = make_user()
    client.force_login(user)
    old = timezone.now() - timedelta(minutes=1)
    User.objects.filter(pk=user.pk).update(last_seen_at=old)
    client.get("/")
    user.refresh_from_db()
    assert user.last_seen_at == old  # within 5 minutes: not rewritten

    stale = timezone.now() - timedelta(minutes=10)
    User.objects.filter(pk=user.pk).update(last_seen_at=stale)
    client.get("/")
    user.refresh_from_db()
    assert user.last_seen_at > stale


# --- Profile ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("205-555-1234", "+12055551234"),
        ("(205) 555 1234", "+12055551234"),
        ("1 205 555 1234", "+12055551234"),
        ("+44 20 7946 0958", "+442079460958"),
    ],
)
def test_normalize_phone(raw, expected):
    assert normalize_phone(raw) == expected


def _profile_post(**extra):
    data = {
        "p-first_name": "Pat",
        "p-last_name": "Spotter",
        "p-callsign": "",
        "p-gmrs_callsign": "",
        "p-emergency_contact_name": "Lee",
        "p-emergency_contact_phone": "205 555 0000",
        "p-spotter_training_first": "",
        "p-spotter_training_latest": "",
        "phones-TOTAL_FORMS": "1",
        "phones-INITIAL_FORMS": "0",
        "phones-MIN_NUM_FORMS": "0",
        "phones-MAX_NUM_FORMS": "1000",
        "phones-0-number": "205-555-1234",
        "phones-0-kind": "mobile",
    }
    data.update(extra)
    return data


def test_profile_completion(client):
    office = Office.objects.create(code="BMX", name="Birmingham", states=["AL"])
    Office.objects.create(code="HUN", name="Huntsville", states=["AL"])
    user = make_user()
    assert not user.profile_complete
    client.force_login(user)
    assert "add a phone number" in client.get("/accounts/profile/").content.decode()

    response = client.post("/accounts/profile/", _profile_post(**{"o-offices": ["BMX"]}))
    assert response.status_code == 302, response.content.decode()[:2000]
    user.refresh_from_db()
    assert user.profile_complete
    assert user.emergency_contact_phone == "+12055550000"
    phone = UserPhone.objects.get(user=user)
    assert (phone.number, phone.is_primary) == ("+12055551234", True)
    # A single CWA becomes primary automatically.
    assert UserOffice.objects.get(user=user).office == office
    assert UserOffice.objects.get(user=user).is_primary


def test_profile_needs_primary_when_several_cwas(client):
    Office.objects.create(code="BMX", name="Birmingham", states=["AL"])
    Office.objects.create(code="HUN", name="Huntsville", states=["AL"])
    client.force_login(make_user())
    response = client.post("/accounts/profile/", _profile_post(**{"o-offices": ["BMX", "HUN"]}))
    assert response.status_code == 200
    assert "Pick which of your CWAs is primary." in response.content.decode()
    response = client.post(
        "/accounts/profile/", _profile_post(**{"o-offices": ["BMX", "HUN"], "o-primary": "HUN"})
    )
    assert response.status_code == 302
    assert UserOffice.objects.get(is_primary=True).office_id == "HUN"


def test_profile_rejects_bad_phone(client):
    client.force_login(make_user())
    response = client.post("/accounts/profile/", _profile_post(**{"phones-0-number": "12"}))
    assert response.status_code == 200
    assert "Enter a phone number" in response.content.decode()


def test_security_pages_render(client):
    client.force_login(make_user())
    for path in ["/accounts/2fa/", "/accounts/3rdparty/", "/accounts/email/"]:
        assert client.get(path).status_code == 200, path


# --- Admin: roles, suspension, admin sign-in -------------------------------------------------


@pytest.fixture
def admin_user():
    return User.objects.create_superuser("boss", "boss@example.org", PASSWORD)


@pytest.mark.urls("spotter.urls_admin")
def test_set_role_and_suspend(client, admin_user):
    target = make_user()
    client.force_login(admin_user)
    url = "/accounts/user/"
    client.post(url, {"action": "make_administrator", "_selected_action": [target.pk]})
    target.refresh_from_db()
    assert target.is_staff
    assert list(target.groups.values_list("name", flat=True)) == ["administrator"]
    client.post(url, {"action": "make_standard", "_selected_action": [target.pk]})
    target.refresh_from_db()
    assert not target.is_staff
    assert list(target.groups.values_list("name", flat=True)) == ["standard"]

    page = client.post(url, {"action": "suspend_users", "_selected_action": [target.pk]})
    assert b"Reason" in page.content
    client.post(
        url,
        {
            "action": "suspend_users",
            "_selected_action": [target.pk],
            "confirm": "1",
            "reason": "Spam reports",
        },
    )
    target.refresh_from_db()
    assert not target.is_active
    assert UserSuspension.objects.get(user=target, lifted_at__isnull=True).reason == "Spam reports"

    client.post(url, {"action": "lift_suspension", "_selected_action": [target.pk]})
    target.refresh_from_db()
    assert target.is_active
    assert UserSuspension.objects.get(user=target).lifted_by == admin_user


def test_suspended_user_is_signed_out(client, synced):
    user = make_user()
    client.force_login(user)
    assert client.get("/accounts/profile/").status_code == 200
    User.objects.filter(pk=user.pk).update(is_active=False)
    assert client.get("/accounts/profile/").status_code == 302


@pytest.mark.urls("spotter.urls_admin")
@override_settings(SERVICE_ROLE="admin")
def test_admin_login_uses_shared_signin(client):
    response = client.get("/login/?next=/config/status/")
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/")
    body = client.get("/accounts/login/").content.decode()
    assert "Sign in" in body and "Accounts are created on the main site" in body
    assert client.get("/accounts/signup/").status_code in (200, 302)
    assert "Create account" not in client.get("/accounts/signup/").content.decode()


@pytest.mark.urls("spotter.urls_admin")
@override_settings(SERVICE_ROLE="admin")
def test_admin_refuses_non_staff(client):
    client.force_login(make_user())
    response = client.get("/login/")
    assert response.status_code == 403
    assert "Not an administrator" in response.content.decode()
    # Staff get the admin panel.
    staff = make_user("staffer", is_staff=True)
    client.force_login(staff)
    assert client.get("/login/").status_code == 302


def test_standard_role_group_exists():
    assert Group.objects.filter(name="standard").exists()


@pytest.mark.urls("spotter.urls_admin")
def test_privacy_editor_publish_preview_and_restore(client, synced):
    url = "/config/accounts/privacy-policy/"
    reader = make_user()
    old = PolicyDocument.objects.get(slug=policies.PRIVACY, is_current=True)
    data = {
        "revision": old.content_sha256,
        "action": "publish",
        "markdown": "# Local policy\n\n**Our terms**\n\n<script>alert(1)</script>",
    }
    client.force_login(reader)
    assert client.post(url, data).status_code == 302
    assert not policies.privacy_override()
    admin = make_user("editor", is_staff=True, is_superuser=True)
    client.force_login(admin)
    assert old.content_sha256 in client.get(url).content.decode()
    preview = client.post(url, data | {"action": "preview"}).content.decode()
    assert "<strong>Our terms</strong>" in preview and "<script>alert" not in preview
    assert not policies.privacy_override()
    for invalid in ["  ", "<script>alert(1)</script>"]:
        assert client.post(url, data | {"markdown": invalid}).status_code == 200
        assert not policies.privacy_override()
    assert client.post(url, data).status_code == 302
    assert policies.sync_policies()[policies.PRIVACY] == "unchanged"
    current = PolicyDocument.objects.get(slug=policies.PRIVACY, is_current=True)
    assert current.title == "Local policy"
    assert current.pk != old.pk
    assert PolicyAcceptance.objects.filter(user=reader, document=old).exists()
    assert not PolicyAcceptance.objects.filter(user=reader, document=current).exists()
    assert client.post(url, data | {"markdown": "Stale edit"}).status_code == 200
    client.logout()
    popup = client.get("/policies/privacy-policy/?popup=1").content.decode()
    assert "<strong>Our terms</strong>" in popup and "<script" not in popup
    assert current.version in popup and "<footer" not in popup
    client.force_login(admin)
    assert (
        client.post(url, {"action": "restore", "revision": current.content_sha256}).status_code
        == 302
    )
    assert not policies.privacy_override()
    old.refresh_from_db()
    assert old.is_current


def test_privacy_popup_and_stale_agreement(client, synced):
    old = PolicyDocument.objects.get(slug=policies.PRIVACY, is_current=True)
    user = make_user(agreed=False)
    client.force_login(user)
    html = client.get("/accounts/agree/").content.decode()
    assert 'id="policy-popup"' in html and old.version in html
    assert policies.publish_privacy("# Revised policy", user, old.content_sha256)
    data = {f"policy_{slug}": "on" for slug in policies.SLUGS} | {
        "age_attested": "on",
        "privacy_version": old.version,
    }
    response = client.post("/accounts/agree/", data)
    assert b"policy changed" in response.content
    assert not PolicyAcceptance.objects.filter(user=user).exists()
    new = PolicyDocument.objects.get(slug=policies.PRIVACY, is_current=True)
    assert (
        client.post("/accounts/agree/", data | {"privacy_version": new.version}).status_code == 302
    )
    assert PolicyAcceptance.objects.filter(user=user, document=new).exists()


def test_signup_requires_current_privacy_version(client, synced):
    data = signup_data()
    del data["privacy_version"]
    response = client.post("/accounts/signup/", data)
    assert b"policy changed" in response.content
    assert not User.objects.filter(email=data["email"]).exists()
