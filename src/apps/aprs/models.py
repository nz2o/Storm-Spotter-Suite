"""The app's own copy of APRS messages and bulletins (FR-175 to FR-177), kept for Config →
APRS → Message retention (default 30 days) and deleted by a daily job; the monitor keeps
them only 72 hours.

Who a row is for: ``watched_call`` (a callsign watched in Config → APRS; the callsign's
audience sees it), ``to_user`` / ``from_user`` (a person who turned on APRS messages: only
they see it), or a bulletin (shown when Config → APRS says so). One row can be several.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q


class AprsMessage(models.Model):
    class Kind(models.TextChoices):
        MESSAGE = "message", "Message"
        BULLETIN = "bulletin", "Bulletin"

    id = models.BigAutoField(primary_key=True)
    monitor_id = models.BigIntegerField(unique=True)  # the monitor's row; retries merge there
    kind = models.CharField(max_length=8, choices=Kind.choices)
    source = models.CharField(max_length=9)
    addressee = models.CharField(max_length=9)
    text = models.CharField(max_length=200)
    msgno = models.CharField(max_length=5, blank=True, default="")
    # Bulletins: BLN<id><group>, e.g. BLN1ARES → "1", "ARES".
    bulletin_id = models.CharField(max_length=1, blank=True, default="")
    group = models.CharField(max_length=5, blank=True, default="")
    via_rf = models.BooleanField(default=False)
    igate = models.CharField(max_length=9, blank=True, default="")
    first_heard = models.DateTimeField()
    last_heard = models.DateTimeField()
    heard_count = models.IntegerField(default=1)
    watched_call = models.CharField(max_length=9, blank=True, default="")
    to_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
        related_name="+", db_index=False,
    )  # fmt: skip
    from_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
        related_name="+", db_index=False,
    )  # fmt: skip

    class Meta:
        db_table = "aprs_message"
        indexes = [
            models.Index(
                fields=["to_user", "first_heard"], name="aprs_message_to_user",
                condition=Q(to_user__isnull=False),
            ),
            models.Index(
                fields=["from_user", "first_heard"], name="aprs_message_from_user",
                condition=Q(from_user__isnull=False),
            ),
            models.Index(
                fields=["watched_call", "first_heard"], name="aprs_message_watched",
                condition=~Q(watched_call=""),
            ),
            models.Index(
                fields=["first_heard"], name="aprs_message_bulletin",
                condition=Q(kind="bulletin"),
            ),
            models.Index(fields=["last_heard"], name="aprs_message_last_heard"),
        ]  # fmt: skip
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=["message", "bulletin"]), name="aprs_message_kind"
            ),
            models.CheckConstraint(condition=Q(heard_count__gte=1), name="aprs_message_heard"),
        ]
