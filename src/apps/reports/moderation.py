"""Code of Conduct flags and moderation (FR-106, FR-107; owner decision 2026-12-04).

- Any approved user can flag someone else's storm report as breaking the Code of Conduct,
  with a reason.
- Moderators (the moderator role, administrators) see open flags and either hide the
  report or dismiss the flags. Hiding works like net control's Reject: the report leaves
  the map and lists, and its Slack post becomes "removed by net control/admin". A moderator
  can unhide what moderation hid. Only administrators delete reports (Django admin, FR-118).
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import ContentFlag, SpotterReport

HIDDEN_PREFIX = "Code of Conduct"


class ModerationError(Exception):
    pass


def can_flag(user, report):
    from .access import can_see_details

    return (
        can_see_details(user) and report.submitted_by_id != user.pk and report.rejected_at is None
    )


def can_moderate(user):
    from .access import can_see_details

    if not can_see_details(user):
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=["moderator", "administrator"]).exists()


def open_flag_count():
    return ContentFlag.objects.filter(outcome="").values("report").distinct().count()


def flag(report, user, reason, note=""):
    """Returns the flag (or the person's existing open flag on this report)."""
    if reason not in ContentFlag.Reason.values:
        raise ModerationError("Choose what's wrong with it.")
    if not can_flag(user, report):
        raise ModerationError("You can't flag this report.")
    note = (note or "").strip()[:500]
    if reason == ContentFlag.Reason.OTHER and not note:
        raise ModerationError("Say what's wrong with it.")
    try:
        with transaction.atomic():
            return ContentFlag.objects.create(
                report=report, flagged_by=user, flagged_at=timezone.now(), reason=reason, note=note
            )
    except IntegrityError:
        return ContentFlag.objects.get(report=report, flagged_by=user, outcome="")


def _refresh_slack(report):
    from apps.slack.tasks import refresh_spotter_post

    transaction.on_commit(lambda: refresh_spotter_post.delay(report.pk))


def _decide(report, by, outcome, note):
    ContentFlag.objects.filter(report=report, outcome="").update(
        outcome=outcome, decided_at=timezone.now(), decided_by=by, decision_note=note[:500]
    )


def hide(report, by, reason, note=""):
    """Hide a report for a Code of Conduct problem; its open flags are closed as hidden."""
    if not can_moderate(by):
        raise ModerationError("Only moderators can hide reports.")
    if reason not in ContentFlag.Reason.values:
        raise ModerationError("Choose why it's hidden.")
    label = f"{HIDDEN_PREFIX}: {ContentFlag.Reason(reason).label}"
    with transaction.atomic():
        report = SpotterReport.objects.select_for_update().get(pk=report.pk)
        if report.rejected_at is None:
            report.rejected_at, report.rejected_by = timezone.now(), by
            report.rejected_reason = label[:300]
            report.modified_by = by
            report.save(
                update_fields=[
                    "rejected_at", "rejected_by", "rejected_reason", "modified_by", "modified_at",
                ]
            )  # fmt: skip
            _refresh_slack(report)
        _decide(report, by, ContentFlag.Outcome.HIDDEN, note or label)
    return report


def hidden_by_moderation(report):
    return bool(report.rejected_at) and report.rejected_reason.startswith(HIDDEN_PREFIX)


def unhide(report, by):
    if not can_moderate(by):
        raise ModerationError("Only moderators can unhide reports.")
    with transaction.atomic():
        report = SpotterReport.objects.select_for_update().get(pk=report.pk)
        if not hidden_by_moderation(report):
            raise ModerationError("Only reports hidden by moderation can be unhidden here.")
        report.rejected_at, report.rejected_by, report.rejected_reason = None, None, ""
        report.modified_by = by
        report.save(
            update_fields=[
                "rejected_at", "rejected_by", "rejected_reason", "modified_by", "modified_at",
            ]
        )  # fmt: skip
        _refresh_slack(report)
    return report


def dismiss(report, by, note=""):
    if not can_moderate(by):
        raise ModerationError("Only moderators can dismiss flags.")
    _decide(report, by, ContentFlag.Outcome.DISMISSED, (note or "").strip())
