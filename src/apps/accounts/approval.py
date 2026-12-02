"""Account approval: every account needs a human's OK (owner decision, replaces FR-47's
anonymous moderation queue). Signups start "pending"; an administrator approves or
rejects them in Config -> Accounts, or creates the account themselves (approved)."""

import logging

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apps.core.crypto import SecretUnavailable, decrypt, encrypt
from apps.core.models import SiteSetting

from .models import User

logger = logging.getLogger(__name__)
STANDARD_ROLE = "standard"
NOTIFY_KEY = "accounts.notify"
AUTO_APPROVE_KEY = "accounts.auto_approve_our_slack"


def pending_users():
    return User.objects.filter(approval_status=User.Approval.PENDING).order_by("date_joined")


def pending_count():
    return pending_users().count()


def _add_standard_role(user):
    group = Group.objects.filter(name=STANDARD_ROLE).first()
    if group:
        user.groups.add(group)


def approve(user, by, note="", trained=False):
    with transaction.atomic():
        user.approval_status = User.Approval.APPROVED
        user.approval_decided_by = by
        user.approval_decided_at = timezone.now()
        user.approval_note = note
        user.is_active = True
        user.modified_by = by
        user.save(
            update_fields=[
                "approval_status",
                "approval_decided_by",
                "approval_decided_at",
                "approval_note",
                "is_active",
                "modified_by",
                "modified_at",
            ]
        )
        _add_standard_role(user)
        if trained:
            set_trained_spotter(user, by, True)
    _email(
        user,
        "Your account is approved",
        f"Hello {user.first_name or user.username},\n\nAn administrator approved your Storm "
        f"Spotter Suite account. You can sign in at {settings.PUBLIC_BASE_URL}/accounts/login/\n",
    )


def reject(user, by, reason):
    if not reason.strip():
        raise ValueError("A reason is required to reject an account request.")
    user.approval_status = User.Approval.REJECTED
    user.approval_decided_by = by
    user.approval_decided_at = timezone.now()
    user.approval_note = reason.strip()
    user.is_active = False
    user.modified_by = by
    user.save(
        update_fields=[
            "approval_status",
            "approval_decided_by",
            "approval_decided_at",
            "approval_note",
            "is_active",
            "modified_by",
            "modified_at",
        ]
    )
    _email(
        user,
        "Your account request",
        f"Hello {user.first_name or user.username},\n\nAn administrator reviewed your Storm "
        "Spotter Suite account request and did not approve it.\n",
    )


def _email(user, subject, body):
    if not (settings.EMAIL_HOST and user.email):
        return
    try:
        send_mail(
            settings.ACCOUNT_EMAIL_SUBJECT_PREFIX + subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
        )
    except Exception:
        logger.exception("could not email %s about their account", user.pk)


# --- settings -------------------------------------------------------------------------------


def _get(key, default):
    row = SiteSetting.objects.filter(key=key).first()
    return row.value if row is not None else default


def auto_approve_our_slack():
    return bool(_get(AUTO_APPROVE_KEY, False))


def set_auto_approve_our_slack(enabled, by):
    SiteSetting.objects.update_or_create(
        key=AUTO_APPROVE_KEY, defaults={"value": bool(enabled), "updated_by": by}
    )


def notify_settings():
    """{"channel_id": str, "webhook": encrypted str}."""
    return _get(NOTIFY_KEY, {}) or {}


def save_notify_settings(channel_id, webhook_url, by, clear_webhook=False):
    current = notify_settings()
    webhook = current.get("webhook", "")
    if clear_webhook:
        webhook = ""
    elif webhook_url.strip():
        webhook = encrypt(webhook_url.strip())
    SiteSetting.objects.update_or_create(
        key=NOTIFY_KEY,
        defaults={
            "value": {"channel_id": channel_id.strip(), "webhook": webhook},
            "is_secret": True,
            "updated_by": by,
        },
    )


def request_summary(user):
    """How they signed up, for the queue (no secrets)."""
    from allauth.socialaccount.models import SocialAccount

    from .signin import PROVIDERS_BY_ID, slack_ids

    parts = []
    for account in SocialAccount.objects.filter(user=user):
        label = PROVIDERS_BY_ID.get(account.provider)
        name = label.label if label else account.provider
        if account.provider == "slack":
            team, _ = slack_ids(account.extra_data or {}, account.uid)
            name += f" ({team})" if team else ""
        parts.append(name)
    return ", ".join(parts) or "email + password"


def notify_new_request(user, test=False):
    """Short Slack notice of a new request. Never includes contact details."""
    from apps.slack import relay
    from apps.slack.delivery import DeliveryError
    from apps.slack.models import DeliveryMethod

    cfg = notify_settings()
    config = relay._config()
    name = user.get_full_name() or user.username
    admin_base = settings.ADMIN_BASE_URL
    where = (
        f"<{admin_base}/config/accounts/|review in the admin panel>"
        if admin_base
        else ("review it in the admin panel (Config → Accounts)")
    )
    text = f"👤 Account request: {name} — {where}"
    if test:
        text = f"🧪 TEST — account request notices will look like this. {where}"
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    try:
        if config.delivery_method == DeliveryMethod.BOT and cfg.get("channel_id"):
            token = decrypt(config.bot_token_encrypted)
            if token:
                relay.make_bot(token).post(cfg["channel_id"], text, blocks)
                return True
        if cfg.get("webhook"):
            relay.make_webhook(decrypt(cfg["webhook"])).post(text, blocks)
            return True
    except (DeliveryError, SecretUnavailable):
        logger.exception("account request notice to Slack failed")
    return False


def set_trained_spotter(user, by, trained):
    """An administrator marks (or unmarks) someone as a trained spotter."""
    if trained == user.is_trained_spotter:
        return
    user.trained_spotter_at = timezone.now() if trained else None
    user.trained_spotter_by = by if trained else None
    user.modified_by = by
    user.save(
        update_fields=["trained_spotter_at", "trained_spotter_by", "modified_by", "modified_at"]
    )


NET_CONTROL_ROLE = "net_control"


def set_net_control(user, by, on):
    """An administrator grants (or removes) the Net control role: start a net any time and
    take over NCS (owner decision 2026-12-01)."""
    group, _ = Group.objects.get_or_create(name=NET_CONTROL_ROLE)
    if on:
        user.groups.add(group)
    else:
        user.groups.remove(group)
    user.modified_by = by
    user.save(update_fields=["modified_by", "modified_at"])
