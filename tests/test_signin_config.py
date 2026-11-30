"""Config -> Sign-in: providers from encrypted settings, Slack workspace allow-list,
password on/off, and the console page."""

import pytest
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialLogin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory

from apps.accounts import signin
from apps.accounts.adapters import SocialAccountAdapter, link_slack_user
from apps.accounts.models import User
from apps.core.models import SiteSetting
from apps.slack.models import SlackConfig

pytestmark = pytest.mark.django_db
PASSWORD = "a-Long-test-passphrase-42"  # noqa: S105


def enable(provider_id, client_id="cid-123", secret="shh-secret", tenant=""):  # noqa: S107
    signin.save_provider(
        provider_id, enabled=True, client_id=client_id, secret=secret, tenant=tenant, user=None
    )


def _request():
    request = RequestFactory().get("/")
    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    return request


def slack_login(team="T0OURS", user_id="U0PAT", user=None):
    account = SocialAccount(
        provider="slack",
        uid=f"{team}_{user_id}",
        extra_data={
            "https://slack.com/team_id": team,
            "https://slack.com/user_id": user_id,
            "given_name": "Pat",
            "family_name": "Spotter",
            "email": "pat@example.org",
        },
    )
    return SocialLogin(account=account, user=user or User())


# --- Providers --------------------------------------------------------------------------------


def test_secrets_are_stored_encrypted():
    enable("google", secret="very-secret-value")  # noqa: S106
    row = SiteSetting.objects.get(key="signin.google")
    assert row.is_secret
    assert "very-secret-value" not in str(row.value)
    assert signin.provider_config("google").secret() == "very-secret-value"


def test_blank_secret_keeps_existing():
    enable("google", secret="first")  # noqa: S106
    signin.save_provider("google", enabled=True, client_id="cid-2", secret="", tenant="", user=None)
    cfg = signin.provider_config("google")
    assert (cfg.client_id, cfg.secret()) == ("cid-2", "first")


def test_list_apps_only_ready_providers():
    adapter = SocialAccountAdapter()
    assert adapter.list_apps(None) == []
    enable("google")
    enable("microsoft", tenant="organizations")
    signin.save_provider(
        "slack", enabled=True, client_id="", secret="", tenant="", user=None
    )  # incomplete: hidden
    apps = {a.provider: a for a in adapter.list_apps(None)}
    assert set(apps) == {"google", "microsoft"}
    assert apps["google"].secret == "shh-secret"  # noqa: S105
    assert apps["microsoft"].settings == {"tenant": "organizations"}
    assert [a.provider for a in adapter.list_apps(None, provider="google")] == ["google"]
    assert not SocialApp.objects.exists()  # never written to allauth's plaintext table


def test_login_page_orders_providers_slack_google_first(client):
    assert "Sign in with Google" not in client.get("/accounts/login/").content.decode()
    enable("microsoft")
    enable("google")
    enable("slack")
    body = client.get("/accounts/login/").content.decode()
    slack, google, microsoft = (
        body.index("Sign in with Slack"),
        body.index("Sign in with Google"),
        body.index("Sign in with Microsoft"),
    )
    assert slack < google < microsoft
    assert "provider-slack prominent" in body and "provider-google prominent" in body
    assert "provider-microsoft prominent" not in body
    assert "Sign in with a passkey" in body
    assert "magic" not in body.lower() and "sign-in code" not in body


def test_disabled_provider_cannot_start_login(client):
    enable("google")
    assert client.post("/accounts/google/login/").status_code == 302  # off to Google
    signin.save_provider("google", enabled=False, client_id="cid", secret="", tenant="", user=None)
    assert client.post("/accounts/google/login/").status_code == 404
    assert client.post("/accounts/microsoft/login/").status_code == 404  # never configured
    # Hidden, not gone: already-linked accounts still display.
    assert SocialAccountAdapter().list_apps(None)[0].settings == {"hidden": True}


def test_sign_in_through_switched_off_provider_refused():
    enable("google")
    signin.save_provider("google", enabled=False, client_id="cid", secret="", tenant="", user=None)
    account = SocialAccount(provider="google", uid="123", extra_data={})
    with pytest.raises(ImmediateHttpResponse):
        SocialAccountAdapter().pre_social_login(
            _request(), SocialLogin(account=account, user=User())
        )


# --- Slack workspaces ------------------------------------------------------------------------


@pytest.fixture
def slack_on():
    enable("slack")


def test_slack_from_untrusted_workspace_refused(slack_on):
    adapter = SocialAccountAdapter()
    with pytest.raises(ImmediateHttpResponse):
        adapter.pre_social_login(_request(), slack_login(team="T0STRANGER"))


def test_slack_from_our_workspace_and_trusted_allowed(slack_on):
    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS", "team_name": "Ours"})
    signin.add_trusted_workspace("t0friends", "Friends", None)
    adapter = SocialAccountAdapter()
    adapter.pre_social_login(_request(), slack_login(team="T0OURS"))
    adapter.pre_social_login(_request(), slack_login(team="T0FRIENDS"))
    assert signin.allowed_slack_teams() == {"T0OURS", "T0FRIENDS"}
    signin.remove_trusted_workspace("T0FRIENDS", None)
    with pytest.raises(ImmediateHttpResponse):
        adapter.pre_social_login(_request(), slack_login(team="T0FRIENDS"))


def test_other_providers_not_checked_against_workspaces():
    enable("google")
    account = SocialAccount(provider="google", uid="123", extra_data={})
    SocialAccountAdapter().pre_social_login(_request(), SocialLogin(account=account, user=User()))


def test_slack_names_filled_from_oidc_claims():
    sociallogin = slack_login()
    user = SocialAccountAdapter().populate_user(_request(), sociallogin, {"email": "p@x.org"})
    assert (user.first_name, user.last_name) == ("Pat", "Spotter")


def test_slack_user_id_linked_only_for_our_workspace():
    SlackConfig.objects.update_or_create(pk=1, defaults={"team_id": "T0OURS"})
    user = User.objects.create_user("pat", "pat@example.org", PASSWORD)
    link_slack_user(user, "T0OTHER", "U0PAT")
    user.refresh_from_db()
    assert user.slack_user_id is None
    link_slack_user(user, "T0OURS", "U0PAT")
    user.refresh_from_db()
    assert user.slack_user_id == "U0PAT"
    # Never steals an ID already linked to someone else.
    other = User.objects.create_user("lee", "lee@example.org", PASSWORD)
    link_slack_user(other, "T0OURS", "U0PAT")
    other.refresh_from_db()
    assert other.slack_user_id is None


# --- Email + password switch ------------------------------------------------------------------


def test_password_off_closes_signup_and_non_staff_password_login(client):
    User.objects.create_user("pat", "pat@example.org", PASSWORD)
    User.objects.create_user("boss", "boss@example.org", PASSWORD, is_staff=True)
    signin.set_password_enabled(False, None)
    assert "Create account" not in client.get("/accounts/signup/").content.decode()
    response = client.post("/accounts/login/", {"login": "pat@example.org", "password": PASSWORD})
    assert response.status_code == 200
    assert "Password sign-in is turned off" in response.content.decode()
    response = client.post("/accounts/login/", {"login": "boss@example.org", "password": PASSWORD})
    assert response.status_code == 302  # staff break-glass


# --- Console page ------------------------------------------------------------------------------


@pytest.fixture
def staff_client(client):
    client.force_login(User.objects.create_superuser("root", "root@example.org", PASSWORD))
    return client


@pytest.mark.urls("spotter.urls_admin")
def test_console_signin_page_and_saves(staff_client, settings):
    settings.PUBLIC_BASE_URL = "https://spotter.example.org"
    settings.ADMIN_BASE_URL = "https://admin.example.org"
    body = staff_client.get("/config/signin/").content.decode()
    assert "https://spotter.example.org/accounts/google/login/callback/" in body
    assert "https://admin.example.org/accounts/slack/login/callback/" in body
    assert "always allowed" in body

    response = staff_client.post("/config/signin/google/", {"google-enabled": "on"})
    assert response.status_code == 200
    assert "Needed to turn this on." in response.content.decode()

    staff_client.post(
        "/config/signin/google/",
        {"google-enabled": "on", "google-client_id": "abc", "google-client_secret": "xyz"},
    )
    assert signin.provider_config("google").ready

    staff_client.post("/config/signin/workspaces/", {"team_id": "T0ABCDEF", "label": "Club"})
    assert signin.trusted_workspaces() == [{"team_id": "T0ABCDEF", "label": "Club"}]
    response = staff_client.post("/config/signin/workspaces/", {"team_id": "nope"})
    assert "looks like T0123ABCD" in response.content.decode()
    staff_client.post("/config/signin/workspaces/T0ABCDEF/remove/")
    assert signin.trusted_workspaces() == []

    staff_client.post("/config/signin/password/", {})
    assert not signin.password_enabled()
    staff_client.post("/config/signin/password/", {"enabled": "1"})
    assert signin.password_enabled()


@pytest.mark.urls("spotter.urls_admin")
def test_manifest_has_signin_scopes_and_callbacks(staff_client, settings):
    settings.PUBLIC_BASE_URL = "https://spotter.example.org"
    settings.ADMIN_BASE_URL = "https://admin.example.org"
    manifest = staff_client.get("/config/slack/manifest.json?method=bot").json()
    assert manifest["oauth_config"]["scopes"]["user"] == ["openid", "email", "profile"]
    assert manifest["oauth_config"]["redirect_urls"] == [
        "https://spotter.example.org/accounts/slack/login/callback/",
        "https://admin.example.org/accounts/slack/login/callback/",
    ]


# --- Two-factor storage -----------------------------------------------------------------------


def test_totp_secret_encrypted_and_shared_passkey_domain(settings, rf):
    from allauth.core import context

    from apps.accounts.adapters import MFAAdapter

    adapter = MFAAdapter()
    stored = adapter.encrypt("JBSWY3DPEHPK3PXP")
    assert stored != "JBSWY3DPEHPK3PXP"
    assert adapter.decrypt(stored) == "JBSWY3DPEHPK3PXP"

    settings.ALLOWED_HOSTS = [".example.org"]
    request = rf.get("/", HTTP_HOST="spotter-admin.example.org")
    with context.request_context(request):
        assert adapter.get_public_key_credential_rp_entity()["id"] == "spotter-admin.example.org"
        settings.WEBAUTHN_RP_ID = "example.org"
        assert adapter.get_public_key_credential_rp_entity()["id"] == "example.org"
