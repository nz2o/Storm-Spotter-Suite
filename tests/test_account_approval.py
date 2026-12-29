"""Account approval: every account needs an administrator's OK (human in the loop)."""

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory

from apps.accounts import approval, policies, signin
from apps.accounts.adapters import SocialAccountAdapter
from apps.accounts.models import User, UserPhone
from apps.core.crypto import encrypt
from apps.slack import relay
from apps.slack.models import SlackConfig

from .test_ingest_relay import FakeBot, FakeWebhook

pytestmark = pytest.mark.django_db
PASSWORD = "a-Long-test-passphrase-42"  # noqa: S105


def signup_data(**overrides):
    data = {
        "email": "new@example.org",
        "password1": PASSWORD,
        "password2": PASSWORD,
        "first_name": "Sam",
        "last_name": "Storm",
        "phone_number": "(205) 555-1234",
        "age_attested": "on",
    }
    for slug in policies.SLUGS:
        data[f"policy_{slug}"] = "on"
    for doc in policies.current_documents():
        if doc.slug == policies.PRIVACY:
            data["privacy_version"] = doc.version
    data.update(overrides)
    return data


@pytest.fixture
def synced():
    policies.sync_policies()


@pytest.fixture
def admin_user():
    return User.objects.create_superuser("boss", "boss@example.org", PASSWORD)


@pytest.fixture
def pending_user(synced):
    user = User.objects.create_user(
        "sam", "sam@example.org", PASSWORD, first_name="Sam", last_name="Storm"
    )
    user.approval_status = User.Approval.PENDING
    user.save()
    policies.record_acceptances(user, policies.current_documents(), None)
    UserPhone.objects.create(user=user, number="+12055551234", is_primary=True)
    return user


@pytest.fixture
def bot(monkeypatch):
    fake = FakeBot()
    monkeypatch.setattr(relay, "make_bot", lambda token: fake)
    config = SlackConfig.objects.get(id=1)
    config.delivery_method = "bot"
    config.bot_token_encrypted = encrypt("xoxb-test")
    config.save()
    return fake


# --- Requesting an account -------------------------------------------------------------------


def test_existing_and_admin_made_accounts_are_approved():
    assert User.objects.create_user("x", "x@example.org", PASSWORD).is_approved
    assert User.objects.create_superuser("y", "y@example.org", PASSWORD).is_approved


def test_signup_requires_phone(client, synced):
    response = client.post("/accounts/signup/", signup_data(phone_number=""))
    assert response.status_code == 200
    assert not User.objects.exists()
    response = client.post("/accounts/signup/", signup_data(phone_number="12"))
    assert "Enter a phone number" in response.content.decode()


def test_signup_creates_pending_request_and_notifies(client, synced, bot, settings):
    settings.ADMIN_BASE_URL = "https://admin.example.org"
    approval.save_notify_settings("C0ADMINS", "", None)
    with pytest.MonkeyPatch.context():
        response = client.post("/accounts/signup/", signup_data())
    assert response.status_code == 302
    user = User.objects.get(email="new@example.org")
    assert user.approval_status == "pending"
    assert UserPhone.objects.get(user=user).number == "+12055551234"
    # transaction.on_commit doesn't fire inside the test transaction; call it directly.
    assert approval.notify_new_request(user)
    _, channel, text, *_ = bot.calls[-1]
    assert channel == "C0ADMINS"
    assert "Sam Storm" in text and "https://admin.example.org/config/accounts/" in text
    assert "555" not in text and "new@example.org" not in text  # never contact details


def test_notify_by_webhook(monkeypatch):
    hook = FakeWebhook()
    monkeypatch.setattr(relay, "make_webhook", lambda url: hook)
    approval.save_notify_settings("", "https://hooks.slack.com/services/T/B/x", None)
    user = User.objects.create_user("a", "a@example.org", PASSWORD, first_name="Ann")
    assert approval.notify_new_request(user)
    assert "Ann" in hook.posts[0]


def test_notify_does_nothing_unconfigured():
    user = User.objects.create_user("a", "a@example.org", PASSWORD)
    assert approval.notify_new_request(user) is False


def test_pending_user_only_reaches_account_pages(client, pending_user):
    client.force_login(pending_user)
    for path in ["/", "/report/"]:
        response = client.get(path)
        assert response.status_code == 302, path
        assert response["Location"] == "/accounts/pending/"
    assert "waiting for approval" in client.get("/accounts/pending/").content.decode()
    assert client.get("/accounts/profile/").status_code == 200
    assert client.get("/policies/disclaimer/").status_code == 200
    assert client.post("/accounts/logout/").status_code == 302


# --- Deciding ----------------------------------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_console_lists_and_approves(client, admin_user, pending_user, settings):
    settings.SERVICE_ROLE = "admin"
    client.force_login(admin_user)
    body = client.get("/config/accounts/").content.decode()
    assert "Sam Storm" in body and "+12055551234" in body and "sam@example.org" in body
    assert 'class="count-badge">1<' in body  # tab badge
    client.post(f"/config/accounts/{pending_user.pk}/approve/")
    pending_user.refresh_from_db()
    assert pending_user.is_approved
    assert pending_user.approval_decided_by == admin_user
    assert pending_user.groups.filter(name="standard").exists()


def test_approved_user_starts_onboarding(client, pending_user, admin_user):
    approval.approve(pending_user, admin_user)
    client.force_login(pending_user)
    assert client.get("/")["Location"] == "/accounts/welcome/"


@pytest.mark.urls("spotter.urls_admin")
def test_console_reject_needs_reason(client, admin_user, pending_user):
    client.force_login(admin_user)
    url = f"/config/accounts/{pending_user.pk}/reject/"
    response = client.post(url, {f"r{pending_user.pk}-reason": ""})
    assert response.status_code == 200
    pending_user.refresh_from_db()
    assert pending_user.approval_status == "pending"
    client.post(url, {f"r{pending_user.pk}-reason": "Not a known spotter"})
    pending_user.refresh_from_db()
    assert pending_user.approval_status == "rejected"
    assert not pending_user.is_active
    assert pending_user.approval_note == "Not a known spotter"


def test_rejected_user_cannot_sign_in(client, pending_user, admin_user):
    approval.reject(pending_user, admin_user, "No")
    response = client.post("/accounts/login/", {"login": "sam@example.org", "password": PASSWORD})
    assert response.status_code in (200, 302)
    assert "_auth_user_id" not in client.session


@pytest.mark.urls("spotter.urls_admin")
def test_django_admin_approve_action(client, admin_user, pending_user):
    client.force_login(admin_user)
    client.post(
        "/accounts/user/", {"action": "approve_requests", "_selected_action": [pending_user.pk]}
    )
    pending_user.refresh_from_db()
    assert pending_user.is_approved


# --- Administrator creates the account ---------------------------------------------------------


@pytest.mark.urls("spotter.urls_admin")
def test_add_person(client, admin_user):
    client.force_login(admin_user)
    data = {
        "first_name": "Lee",
        "last_name": "Hail",
        "email": "Lee@Example.org",
        "phone_number": "205 555 7777",
        "callsign": "k4lee",
    }
    client.post("/config/accounts/add/", data)
    user = User.objects.get(email="lee@example.org")
    assert user.is_approved and user.approval_decided_by == admin_user
    assert user.onboarding_step == "welcome"
    assert not user.has_usable_password()
    assert user.callsign == "K4LEE"
    assert EmailAddress.objects.get(user=user).verified
    assert UserPhone.objects.get(user=user).number == "+12055557777"
    assert user.groups.filter(name="standard").exists()
    # Same email again is refused.
    response = client.post("/config/accounts/add/", data)
    assert "already exists" in response.content.decode()


def test_admin_made_account_matched_by_verified_provider_email(admin_user):
    from allauth.account.models import EmailAddress as EA

    from apps.accounts.forms import AddPersonForm

    form = AddPersonForm(
        {
            "first_name": "Lee",
            "last_name": "Hail",
            "email": "lee@example.org",
            "phone_number": "2055557777",
        }
    )
    assert form.is_valid(), form.errors
    user = form.save(admin_user)
    signin.save_provider("google", enabled=True, client_id="c", secret="s", tenant="", user=None)
    account = SocialAccount(provider="google", uid="g-1", extra_data={})
    login = SocialLogin(
        account=account, user=User(), email_addresses=[EA(email="lee@example.org", verified=True)]
    )
    adapter = SocialAccountAdapter()
    provider = adapter.get_provider(None, "google")
    login.provider = provider
    found = adapter.authenticate_by_email(login)
    assert found and found[0] == user
    unverified = SocialLogin(
        account=account, user=User(), email_addresses=[EA(email="lee@example.org", verified=False)]
    )
    unverified.provider = provider
    assert adapter.authenticate_by_email(unverified) is None


# --- Auto-approve option -------------------------------------------------------------------------


def _social_signup(team):
    account = SocialAccount(
        provider="slack",
        uid=f"{team}_U0PAT",
        extra_data={"https://slack.com/team_id": team, "https://slack.com/user_id": "U0PAT"},
    )
    user = User(username=f"pat-{team.lower()}", email=f"pat@{team.lower()}.example.org")
    login = SocialLogin(account=account, user=user)
    request = RequestFactory().get("/")
    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    return SocialAccountAdapter().save_user(request, login, form=None)


def test_auto_approve_approved_workspaces_by_default():
    from apps.accounts import signin

    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS"})
    signin.add_trusted_workspace("T0FRIEND", "Friends", None)
    auto = _social_signup("T0OURS")
    assert auto.is_approved and auto.onboarding_step == "welcome"
    assert _social_signup("T0FRIEND").is_approved
    assert _social_signup("T0OTHER").approval_status == "pending"


def test_auto_approve_only_our_workspace():
    from apps.accounts import signin

    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS"})
    signin.add_trusted_workspace("T0FRIEND", "Friends", None)
    approval.set_slack_auto_approve_mode("ours", None)
    assert _social_signup("T0OURS").is_approved
    assert _social_signup("T0FRIEND").approval_status == "pending"


def test_auto_approve_off():
    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS"})
    approval.set_slack_auto_approve_mode("off", None)
    assert _social_signup("T0OURS").approval_status == "pending"


def test_waiting_person_approved_on_next_slack_sign_in():
    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS"})
    approval.set_slack_auto_approve_mode("off", None)
    user = _social_signup("T0OURS")
    assert user.approval_status == "pending"
    approval.set_slack_auto_approve_mode("trusted", None)
    assert approval.auto_approve_from_slack(user, "T0OURS")
    user.refresh_from_db()
    assert user.is_approved


@pytest.mark.urls("spotter.urls_admin")
def test_accounts_page_shows_automatic_decisions(client, admin_user, settings):
    """An auto-approved Slack sign-up has no approval_decided_by; Recent decisions used to
    crash the page on it (2026-12-06)."""
    settings.SERVICE_ROLE = "admin"
    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS"})
    user = _social_signup("T0OURS")
    assert user.is_approved and user.approval_decided_by is None
    client.force_login(admin_user)
    response = client.get("/config/accounts/")
    assert response.status_code == 200
    assert "automatic" in response.content.decode()


def test_person_filter():
    from apps.core.templatetags.sss_time import person

    assert person(None) == "—" and person(None, "automatic") == "automatic"
    assert person(User(username="kd4x", first_name="Kim", last_name="Doe")) == "Kim Doe"
    assert person(User(username="kd4x")) == "kd4x"
