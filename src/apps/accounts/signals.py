"""Login/logout/failed-login log (FR-63) and Slack account linking."""

import logging
from datetime import timedelta

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver
from django.utils import timezone

from .models import LoginEvent, User
from .policies import client_ip, user_agent

logger = logging.getLogger(__name__)


def auth_method(request, user):
    """How this sign-in happened, from allauth's per-session authentication records:
    "password", a provider id ("slack", "google", …) or "passkey"; "+2fa" when a second
    factor was used too."""
    try:
        from allauth.account.authentication import get_authentication_records

        records = get_authentication_records(request, user) if request is not None else []
    except Exception:
        records = []
    if not records:
        # Email signup signs the new account straight in without an authentication record.
        joined = getattr(user, "date_joined", None)
        if joined and timezone.now() - joined < timedelta(minutes=10):
            return "signup"
        return "session"
    first = records[0]
    method = first.get("method")
    if method == "socialaccount":
        name = first.get("provider") or "social"
    elif method == "mfa" and first.get("type") == "webauthn":
        name = "passkey"
    else:
        name = method or "unknown"
    if any(r.get("method") == "mfa" for r in records[1:]):
        name += "+2fa"
    return name[:20]


def _log(event_type, request, user=None, method="", identifier=""):
    try:
        LoginEvent.objects.create(
            occurred_at=timezone.now(),
            user=user if user is not None and user.pk else None,
            event_type=event_type,
            auth_method=method[:20],
            attempted_identifier=identifier[:254],
            ip_address=client_ip(request),
            user_agent=user_agent(request),
        )
    except Exception:
        # Never block a sign-in because the audit write failed (e.g. missing partition);
        # healthz reports missing partitions.
        logger.exception("could not write login event")


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    _log(LoginEvent.EventType.LOGIN, request, user, auth_method(request, user))
    User.objects.filter(pk=user.pk).update(last_seen_at=timezone.now())
    # The first map after signing in applies "live tracking at sign-in" (start / ask / off).
    if request is not None and hasattr(request, "session"):
        request.session["sss_signed_in"] = True


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        _log(LoginEvent.EventType.LOGOUT, request, user, "")


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    identifier = credentials.get("email") or credentials.get("username") or ""
    user = None
    if identifier:
        user = (
            User.objects.filter(email__iexact=identifier).first()
            or User.objects.filter(username=identifier).first()
        )
    _log(LoginEvent.EventType.LOGIN_FAILED, request, user, "password", identifier)


def _connected(request, sociallogin, **kwargs):
    from .adapters import link_slack_user
    from .approval import auto_grant_public_safety
    from .signin import slack_ids

    account = sociallogin.account
    # Their sign-in photo (FR-180), copied in the background.
    from .avatars import queue_refresh

    queue_refresh(sociallogin.user, account.provider)
    # A provider-verified email in a trusted public safety domain (FR-80).
    auto_grant_public_safety(sociallogin.user)
    if account.provider == "slack":
        team_id, slack_user = slack_ids(account.extra_data or {}, account.uid)
        link_slack_user(sociallogin.user, team_id, slack_user)
        # Someone already waiting who signs in (or connects Slack) from an approved workspace.
        from .approval import auto_approve_from_slack

        auto_approve_from_slack(sociallogin.user, team_id)


def _email_confirmed(request, email_address, **kwargs):
    from .approval import auto_grant_public_safety

    auto_grant_public_safety(email_address.user)


def connect_allauth_signals():
    from allauth.account.signals import email_confirmed
    from allauth.socialaccount.signals import social_account_added, social_account_updated

    email_confirmed.connect(_email_confirmed, dispatch_uid="accounts_public_safety_email")

    social_account_added.connect(_connected, dispatch_uid="accounts_slack_link_added")
    social_account_updated.connect(_connected, dispatch_uid="accounts_slack_link_updated")
