"""allauth adapters: sign-in methods from Config -> Sign-in, and the Slack workspace check."""

import logging

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect

from apps.core.crypto import decrypt, encrypt

from . import signin
from .models import User

logger = logging.getLogger(__name__)


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        """Email + password signup, per Config -> Sign-in. Accounts are created on the
        public site only; the admin panel is for signing in."""
        return settings.SERVICE_ROLE != "admin" and signin.password_enabled()

    def save_user(self, request, user, form, commit=True):
        """Every self-service signup (email or social) is a request an administrator must
        approve before the account can do anything."""
        user.approval_status = User.Approval.PENDING
        return super().save_user(request, user, form, commit=commit)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def list_apps(self, request, provider=None, client_id=None):
        """Provider apps built from the encrypted settings (never the plaintext
        socialaccount_socialapp table). Configured but switched-off providers are
        "hidden": no button, and sign-in through them is refused (see pre_social_login),
        but accounts people already linked still display."""
        from allauth.socialaccount.models import SocialApp

        apps = []
        for cfg, secret in signin.configured_apps():
            if provider and provider != cfg.provider.id:
                continue
            if client_id and client_id != cfg.client_id:
                continue
            app_settings = {"tenant": cfg.tenant} if cfg.provider.id == "microsoft" else {}
            if not cfg.enabled:
                app_settings["hidden"] = True
            apps.append(
                SocialApp(
                    provider=cfg.provider.id,
                    name=cfg.provider.label,
                    client_id=cfg.client_id,
                    secret=secret,
                    settings=app_settings,
                )
            )
        return apps

    def get_app(self, request, provider, client_id=None):
        """A provider with no credentials at all gets a hidden placeholder app, so pages
        listing someone's linked accounts still render (sign-in through it is refused)."""
        from allauth.socialaccount.models import SocialApp

        try:
            return super().get_app(request, provider, client_id=client_id)
        except SocialApp.DoesNotExist:
            if provider not in signin.PROVIDERS_BY_ID:
                raise
            label = signin.PROVIDERS_BY_ID[provider].label
            return SocialApp(provider=provider, name=label, settings={"hidden": True})

    def is_open_for_signup(self, request, sociallogin):
        return settings.SERVICE_ROLE != "admin"

    def pre_social_login(self, request, sociallogin):
        account = sociallogin.account
        if account.provider in signin.PROVIDERS_BY_ID and not signin.provider_enabled(
            account.provider
        ):
            label = signin.PROVIDERS_BY_ID[account.provider].label
            messages.error(request, f"Sign-in with {label} is turned off on this site.")
            raise ImmediateHttpResponse(redirect("account_login"))
        if account.provider != "slack":
            return
        team_id, slack_user = signin.slack_ids(account.extra_data or {}, account.uid)
        if team_id not in signin.allowed_slack_teams():
            logger.info("Slack sign-in refused for untrusted workspace %s", team_id)
            messages.error(
                request,
                "That Slack workspace isn't one this site trusts for sign-in. Use the "
                "workspace this site's alerts are posted in, or another sign-in option.",
            )
            raise ImmediateHttpResponse(redirect("account_login"))
        if sociallogin.is_existing:
            link_slack_user(sociallogin.user, team_id, slack_user)

    def populate_user(self, request, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        extra = sociallogin.account.extra_data or {}
        # Sign in with Slack / OIDC put names at the top level.
        if not user.first_name and extra.get("given_name"):
            user.first_name = extra["given_name"]
        if not user.last_name and extra.get("family_name"):
            user.last_name = extra["family_name"]
        if not (user.first_name or user.last_name) and extra.get("name"):
            first, _, last = extra["name"].partition(" ")
            user.first_name, user.last_name = first, last
        return user

    def save_user(self, request, sociallogin, form=None):
        # Pending even if a signup ever skips the form (auto-signup): no path around approval.
        sociallogin.user.approval_status = User.Approval.PENDING
        user = super().save_user(request, sociallogin, form)
        if sociallogin.account.provider == "slack":
            team_id, slack_user = signin.slack_ids(
                sociallogin.account.extra_data or {}, sociallogin.account.uid
            )
            link_slack_user(user, team_id, slack_user)
            from . import approval

            approval.auto_approve_from_slack(user, team_id)
        from . import approval

        approval.auto_grant_public_safety(user)
        from .avatars import queue_refresh

        queue_refresh(user, sociallogin.account.provider)  # their sign-in photo (FR-180)
        return user


def link_slack_user(user, team_id, slack_user):
    """Remember the person's Slack user ID in OUR workspace (for @mentions in relays)."""
    ours, _ = signin.our_slack_team()
    if not (user and user.pk and slack_user and ours and team_id == ours):
        return
    if user.slack_user_id == slack_user:
        return
    if User.objects.filter(slack_user_id=slack_user).exclude(pk=user.pk).exists():
        return
    User.objects.filter(pk=user.pk).update(slack_user_id=slack_user)
    user.slack_user_id = slack_user


def slack_link(user):
    """(slack_user_id, why_not) for direct messages. Fills in a missing ID from a linked Sign in
    with Slack account (linked before the bot's workspace was set, say). why_not is "" when
    linked, else "none" (no Slack sign-in), "other" (another workspace), "nobot" (the relay
    bot's workspace isn't known yet) or "taken" (that Slack user is on another account)."""
    if user.slack_user_id:
        return user.slack_user_id, ""
    from allauth.socialaccount.models import SocialAccount

    accounts = list(SocialAccount.objects.filter(user=user, provider="slack"))
    if not accounts:
        return "", "none"
    ours, _ = signin.our_slack_team()
    if not ours:
        return "", "nobot"
    for account in accounts:
        team_id, slack_user = signin.slack_ids(account.extra_data or {}, account.uid)
        if team_id == ours and slack_user:
            link_slack_user(user, team_id, slack_user)
            return (user.slack_user_id, "") if user.slack_user_id else ("", "taken")
    return "", "other"


class MFAAdapter(DefaultMFAAdapter):
    """Authenticator-app secrets encrypted at rest (same key as the Slack secrets), and an
    optional shared passkey domain so one passkey works on both the public and admin hosts."""

    def encrypt(self, text):
        return encrypt(text)

    def decrypt(self, encrypted_text):
        return decrypt(encrypted_text)

    def get_public_key_credential_rp_entity(self):
        entity = super().get_public_key_credential_rp_entity()
        if settings.WEBAUTHN_RP_ID:
            entity["id"] = settings.WEBAUTHN_RP_ID
        entity["name"] = "Storm Spotter Suite"
        return entity
