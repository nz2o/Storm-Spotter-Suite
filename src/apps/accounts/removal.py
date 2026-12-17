"""Removing an account (FR-102, FR-109).

Two modes:

- delete: the account and everything it submitted (spotter reports and their Slack log
  rows, phones, CWAs, emails, linked sign-ins, passkeys/2FA, policy agreements, login
  events, suspension history) are deleted. The bot's Slack posts of those reports are
  deleted too; webhook posts can't be, and are counted so the admin can remove them by
  hand. Always used for "under 13": COPPA asks an operator who learns it holds a child's
  personal information without parental consent to delete it.
- anonymize: personal details are erased and sign-in is blocked, but the account row stays
  (as "removed-<id>") so the reports it sent are kept, without a name or callsign.

A UserRemoval row records who did it, when and why, and nothing about the person.
Staff accounts can't be removed here: take away their admin access first.
"""

import logging
import re

from django.db import models, transaction
from django.utils import timezone

from .models import (
    LoginEvent,
    PolicyAcceptance,
    SavedPlace,
    User,
    UserOffice,
    UserPhone,
    UserPreferences,
    UserRemoval,
    UserSuspension,
)

logger = logging.getLogger(__name__)


class RemovalBlocked(Exception):
    pass


def check(user, by):
    if user.pk == by.pk:
        raise RemovalBlocked("You can't remove your own account.")
    if user.is_staff or user.is_superuser:
        raise RemovalBlocked(
            "This is a staff account. Take away its admin access (role) first, then remove it."
        )


def summary(user):
    """What a removal would touch, for the confirmation page."""
    from apps.reports.models import SpotterReport
    from apps.slack.models import SlackPost

    reports = SpotterReport.objects.filter(submitted_by=user)
    posts = SlackPost.objects.filter(spotter_report__in=reports, succeeded=True)
    return {
        "reports": reports.count(),
        "slack_bot": posts.filter(delivery_method="bot").exclude(ts="").count(),
        "slack_webhook": posts.filter(delivery_method="webhook").count(),
    }


def _emails(user):
    from allauth.account.models import EmailAddress

    found = {
        e.lower() for e in EmailAddress.objects.filter(user=user).values_list("email", flat=True)
    }
    if user.email:
        found.add(user.email.lower())
    return found


def _sign_in_data(user):
    """Linked sign-ins, emails, passkeys and 2FA: deleted in both modes."""
    from allauth.account.models import EmailAddress
    from allauth.mfa.models import Authenticator
    from allauth.socialaccount.models import SocialAccount

    SocialAccount.objects.filter(user=user).delete()  # tokens cascade
    EmailAddress.objects.filter(user=user).delete()
    Authenticator.objects.filter(user=user).delete()
    UserPhone.objects.filter(user=user).delete()
    UserOffice.objects.filter(user=user).delete()
    SavedPlace.objects.filter(user=user).delete()  # Home / Work: private, never kept
    for avatar in user.avatars.all():  # profile photos (FR-94); post_delete takes the files
        avatar.delete()
    UserPreferences.objects.filter(user=user).delete()  # display settings (FR-84)
    from .models import LocationFix, UserPresence

    LocationFix.objects.filter(user=user).delete()  # location history (FR-85)
    from apps.aprs.messages import forget_user

    forget_user(user)  # their APRS messages (FR-176)
    UserPresence.objects.filter(user=user).delete()
    from .models import CallsignAuthority, CallsignAuthorization

    CallsignAuthorization.objects.filter(user=user).delete()  # callsign lists (FR-153)
    CallsignAuthority.objects.filter(trustee=user).update(trustee=None)
    CallsignAuthority.backup_trustees.through.objects.filter(user=user).delete()
    from apps.placefiles.models import FeedKey

    FeedKey.objects.filter(user=user).delete()  # private placefile links (FR-79)
    from apps.placefiles.lists import forget_user as forget_place_lists

    forget_place_lists(user)  # their own place lists and private icons (FR-90/91)


def _slack_posts_to_delete(reports):
    from apps.slack.models import SlackPost

    posts = SlackPost.objects.filter(spotter_report__in=reports, succeeded=True)
    bot = list(
        posts.filter(delivery_method="bot")
        .exclude(ts="")
        .values_list("channel_id", "ts")
        .distinct()
    )
    webhook = posts.filter(delivery_method="webhook").count()
    return bot, webhook


def _clear_references(user):
    """Null every other nullable pointer at this user (created_by, moderated_by, ...).
    A non-nullable one we don't know how to handle stops the removal."""
    relations = [
        f
        for f in User._meta.get_fields(include_hidden=True)
        if f.auto_created and not f.concrete and (f.one_to_many or f.one_to_one)
    ]
    for rel in relations:
        if rel.on_delete is models.CASCADE:
            continue  # the final user.delete() takes these with it
        field = rel.field
        qs = rel.related_model._base_manager.filter(**{field.name: user})
        if field.null:
            qs.update(**{field.name: None})
        elif qs.exists():
            raise RemovalBlocked(
                f"Other records still depend on this account ({rel.related_model._meta.db_table})."
            )


def _net_roster(user):
    """Their name on net rosters goes. The callsign stays in net logs: it's the record of
    what went out over the air, and callsigns are public (FCC ULS)."""
    from apps.nets.models import LogEntry, NcsShift, Net, Station

    # On chat nets the station *is* the name (FR-153): it goes from the roster, the NCS
    # shifts and the log, unlike a callsign.
    gone = "Removed account"
    names = {s.name for s in Station.objects.filter(user=user, callsign="")}
    names.add((user.get_full_name() or user.username)[:150])
    chat_nets = Net.objects.filter(service=Net.Service.CHAT)
    for station in Station.objects.filter(user=user, callsign=""):
        station.name, station.user = f"{gone} #{station.pk}", None
        station.save(update_fields=["name", "user"])
    Station.objects.filter(user=user).update(name="", user=None)
    NcsShift.objects.filter(user=user, net__in=chat_nets).update(callsign=gone)
    for name in filter(None, names):
        entries = LogEntry.objects.filter(net__in=chat_nets)
        entries.filter(station_callsign__iexact=name).update(station_callsign=gone)
        entries.filter(to_station__iexact=name).update(to_station=gone)
        for row in entries.filter(text__icontains=name):
            row.text = re.sub(re.escape(name), gone, row.text, flags=re.IGNORECASE)
            row.save(update_fields=["text"])


def _delete_everything(user):
    from apps.reports.models import SpotterReport
    from apps.slack.models import SlackPost

    emails = _emails(user)
    reports = SpotterReport.objects.filter(submitted_by=user)
    bot_posts, webhook_left = _slack_posts_to_delete(reports)
    count = reports.count()
    SlackPost.objects.filter(spotter_report__in=reports).delete()
    reports.delete()
    _sign_in_data(user)
    PolicyAcceptance.objects.filter(user=user).delete()
    UserSuspension.objects.filter(user=user).delete()
    LoginEvent.objects.filter(user=user).delete()
    if emails:
        # Failed sign-ins that typed their address but matched no account.
        for email in emails:
            LoginEvent.objects.filter(
                user__isnull=True, attempted_identifier__iexact=email
            ).delete()
    _net_roster(user)
    _clear_references(user)
    user.groups.clear()
    user.user_permissions.clear()
    user.delete()
    return {"reports_deleted": count}, bot_posts, webhook_left


def _anonymize(user):
    from django.db.models import Case, Value, When

    from apps.reports.models import SpotterReport

    reports = SpotterReport.objects.filter(submitted_by=user)
    count = reports.update(
        reporter_name="",
        reporter_callsign="",
        reporter_contact="",
        # Contact details they recorded for third parties go too (a name is required for
        # those sources, so it becomes a placeholder).
        source_name=Case(
            When(source__in=["public", "spotter"], then=Value("(removed)")), default=Value("")
        ),
        source_phone="",
    )
    _net_roster(user)
    _sign_in_data(user)
    LoginEvent.objects.filter(user=user).update(
        ip_address=None, user_agent="", attempted_identifier=""
    )
    user.groups.clear()
    user.user_permissions.clear()
    user.username = f"removed-{user.pk}"
    user.first_name = user.last_name = ""
    user.email = ""
    user.callsign = user.gmrs_callsign = user.slack_user_id = None
    user.dmr_id = user.radio_id = ""
    user.emergency_contact_name = user.emergency_contact_phone = ""
    user.approval_note = ""
    user.spotter_training_first = user.spotter_training_latest = None
    user.trained_spotter_at = user.trained_spotter_by = None
    user.time_zone = ""
    user.zip_code, user.zip_location = "", None
    user.profile_sharing, user.profile_public = {}, False
    user.is_active = False
    user.set_unusable_password()
    user.save()
    return {"reports_anonymized": count}, [], 0


def remove_user(user, by, reason, mode, note="", now=None):
    """Remove an account; returns the UserRemoval row. Raises RemovalBlocked."""
    check(user, by)
    if reason == UserRemoval.Reason.UNDER_13:
        mode = UserRemoval.Mode.DELETE
    if mode not in UserRemoval.Mode.values or reason not in UserRemoval.Reason.values:
        raise RemovalBlocked("Pick a reason and what to do with the data.")
    now = now or timezone.now()
    former_id = user.pk
    with transaction.atomic():
        if mode == UserRemoval.Mode.DELETE:
            counts, bot_posts, webhook_left = _delete_everything(user)
        else:
            counts, bot_posts, webhook_left = _anonymize(user)
        removal = UserRemoval.objects.create(
            former_user_id=former_id,
            reason=reason,
            mode=mode,
            note=note.strip(),
            removed_at=now,
            removed_by=by,
            slack_left=webhook_left,
            **counts,
        )
    if bot_posts:
        deleted, failed = _delete_slack_messages(bot_posts)
        removal.slack_deleted = deleted
        removal.slack_left += failed
        removal.save(update_fields=["slack_deleted", "slack_left"])
    logger.info("User #%s removed (%s, %s) by %s", former_id, reason, mode, by.pk)
    return removal


def _delete_slack_messages(posts):
    """Delete the bot's own messages. Returns (deleted, failed)."""
    from apps.core.crypto import SecretUnavailable, decrypt
    from apps.slack import relay
    from apps.slack.delivery import DeliveryError

    try:
        token = decrypt(relay._config().bot_token_encrypted)
    except SecretUnavailable:
        token = None
    if not token:
        return 0, len(posts)
    bot = relay.make_bot(token)
    deleted = failed = 0
    for channel, ts in posts:
        try:
            bot.delete(channel, ts)
            deleted += 1
        except DeliveryError as exc:
            logger.warning("Couldn't delete Slack message %s/%s: %s", channel, ts, exc)
            failed += 1
    return deleted, failed
