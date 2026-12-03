"""Account approval: every account needs a human's OK (owner decision, replaces FR-47's
anonymous moderation queue). Signups start "pending"; an administrator approves or
rejects them in Config -> Accounts, or creates the account themselves (approved)."""

import logging

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.crypto import SecretUnavailable, decrypt, encrypt
from apps.core.models import SiteSetting

from .models import User

logger = logging.getLogger(__name__)
STANDARD_ROLE = "standard"
NOTIFY_KEY = "accounts.notify"
SLACK_AUTO_KEY = "accounts.slack_auto_approve"
# Who is approved automatically on signing in with Slack (owner decision 2026-12-02: members
# of the approved workspaces, i.e. ours plus Config -> Sign-in's trusted list).
SLACK_AUTO_MODES = {
    "trusted": "Members of any approved Slack workspace (this site's and the trusted ones)",
    "ours": "Members of this site's own Slack workspace only",
    "off": "Nobody: every account waits for a person to approve it",
}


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


def slack_auto_approve_mode():
    mode = _get(SLACK_AUTO_KEY, "trusted")
    return mode if mode in SLACK_AUTO_MODES else "trusted"


def set_slack_auto_approve_mode(mode, by):
    if mode not in SLACK_AUTO_MODES:
        raise ValueError(mode)
    SiteSetting.objects.update_or_create(
        key=SLACK_AUTO_KEY, defaults={"value": mode, "updated_by": by}
    )


def slack_team_auto_approves(team_id):
    """Whether signing in with Slack from this workspace approves a waiting account."""
    from . import signin

    mode = slack_auto_approve_mode()
    if not team_id or mode == "off":
        return False
    ours, _ = signin.our_slack_team()
    if mode == "ours":
        return bool(ours) and team_id == ours
    return team_id in signin.allowed_slack_teams()


def auto_approve_from_slack(user, team_id):
    """Approve a waiting account whose owner signed in with Slack from an approved workspace."""
    if user is None or not user.pk or user.approval_status != User.Approval.PENDING:
        return False
    if not slack_team_auto_approves(team_id):
        return False
    approve(user, by=None, note=f"Auto-approved: signed in with Slack from workspace {team_id}")
    return True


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


# --- roles ------------------------------------------------------------------------------------

SITE_ROLES = {
    "administrator": "Administrator",
    "moderator": "Moderator",
    "standard": "Standard",
}
# Public safety / EMA / NWS (owner decision 2026-12-02): sees the injuries and fatalities
# section of storm reports, like net control.
PUBLIC_SAFETY_ROLE = "public_safety"


class RoleError(Exception):
    pass


def site_role(user):
    names = {g.name for g in user.groups.all()}
    for role in SITE_ROLES:
        if role in names:
            return role
    return "standard"


def _admins():
    return User.objects.filter(is_active=True).filter(
        Q(groups__name="administrator") | Q(is_superuser=True)
    )


def set_site_role(user, by, role):
    """Administrator (admin panel and Config), moderator or standard. Mirrors the admin
    panel's Set role actions: administrators get staff access; others lose it (superusers
    keep theirs)."""
    if role not in SITE_ROLES:
        raise RoleError("Unknown role.")
    if site_role(user) == "administrator" and role != "administrator":
        if by is not None and user.pk == by.pk:
            raise RoleError("You can't remove your own administrator role.")
        if not user.is_superuser and not _admins().exclude(pk=user.pk).distinct().exists():
            raise RoleError("This is the last administrator.")
    groups = {g.name: g for g in Group.objects.filter(name__in=SITE_ROLES)}
    if role not in groups:
        groups[role], _ = Group.objects.get_or_create(name=role)
    with transaction.atomic():
        user.groups.remove(*groups.values())
        user.groups.add(groups[role])
        user.is_staff = role == "administrator" or user.is_superuser
        user.modified_by = by
        user.save(update_fields=["is_staff", "modified_by", "modified_at"])


def set_public_safety(user, by, on):
    group, _ = Group.objects.get_or_create(name=PUBLIC_SAFETY_ROLE)
    if on:
        user.groups.add(group)
    else:
        user.groups.remove(group)
    user.modified_by = by
    user.save(update_fields=["modified_by", "modified_at"])
