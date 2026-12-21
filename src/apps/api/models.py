"""API keys (FR-123, FR-124): per person, for scripts and other systems to read storm reports
and nets. Only a hash of the key is kept; the key itself is shown once, when it's made."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q

SCOPES = {
    "reports": "Storm reports",
    "nets": "Nets: rosters and logs",
}


class ApiKey(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_keys"
    )
    name = models.CharField(max_length=80)
    # The first characters of the key, shown to tell keys apart (never the whole key).
    prefix = models.CharField(max_length=16)
    key_hash = models.CharField(max_length=64)  # sha256 hex; unique (constraint below)
    scopes = ArrayField(models.CharField(max_length=10), default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    # Written at most once a minute per key, not on every request.
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        db_table = "api_key"
        ordering = ["-created_at"]
        constraints = [
            # A constraint rather than unique=True: no varchar_pattern_ops index beside it
            # (keys are only ever looked up by equality).
            models.UniqueConstraint(fields=["key_hash"], name="api_key_key_hash_uniq"),
            models.CheckConstraint(
                condition=Q(scopes__contained_by=list(SCOPES)) & Q(scopes__len__gte=1),
                name="api_key_scopes",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.prefix}…)"

    @property
    def scope_labels(self):
        return [SCOPES[s] for s in self.scopes if s in SCOPES]
