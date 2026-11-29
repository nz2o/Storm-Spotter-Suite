"""Archive-then-drop retention for the partitioned log tables (see RetentionPolicy).

Archiving moves a whole monthly partition from the live table to "<table>_archive" with
DETACH PARTITION / ATTACH PARTITION, so no rows are copied. Detaching keeps the
partition's foreign keys, which are dropped before attaching (the archive has none);
Postgres drops the identity property itself. Archive partitions past their keep period
are detached and dropped.

Runs daily via Celery beat and on demand from the admin panel. DETACH briefly takes an
ACCESS EXCLUSIVE lock on the parent table, hence the off-hours schedule.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from django.db import connection, transaction

from .models import RetentionPolicy
from .partitions import add_months, month_start

_MONTH_SUFFIX = re.compile(r"_p(\d{4})(\d{2})$")


@dataclass
class RetentionResult:
    archived: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)

    def summary(self):
        return (
            f"archived {len(self.archived)} ({', '.join(self.archived) or 'none'}); "
            f"dropped {len(self.dropped)} ({', '.join(self.dropped) or 'none'})"
        )


def _monthly_partitions(cursor, parent):
    """[(partition name, month start)] for partitions named <...>_pYYYYMM, oldest first."""
    cursor.execute(
        "SELECT c.relname FROM pg_inherits i "
        "JOIN pg_class c ON c.oid = i.inhrelid "
        "JOIN pg_class p ON p.oid = i.inhparent "
        "WHERE p.relname = %s",
        [parent],
    )
    found = []
    for (name,) in cursor.fetchall():
        match = _MONTH_SUFFIX.search(name)
        if match:
            found.append((name, datetime(int(match[1]), int(match[2]), 1, tzinfo=UTC)))
    return sorted(found, key=lambda item: item[1])


def apply_retention(policy, now=None):
    """Archive and drop months for one policy. Caller provides the transaction."""
    table = policy.table_name
    archive = f"{table}_archive"
    this_month = month_start(now or datetime.now(UTC))
    archive_cutoff = add_months(this_month, -policy.archive_after_months)
    drop_cutoff = add_months(
        this_month, -(policy.archive_after_months + policy.archive_keep_months)
    )
    result = RetentionResult()
    # Identifiers below come from RetentionPolicy.Table choices and pg_catalog names.
    with connection.cursor() as cursor:
        # Deferred FK checks still pending in this transaction would block ALTER TABLE
        # ("pending trigger events"); run them now.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        for name, start in _monthly_partitions(cursor, table):
            end = add_months(start, 1)
            if end > archive_cutoff:
                continue
            target = f"{archive}_p{start:%Y%m}"
            cursor.execute(f'ALTER TABLE "{table}" DETACH PARTITION "{name}"')
            cursor.execute(
                "SELECT conname FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'f'",
                [name],
            )
            for (constraint,) in cursor.fetchall():
                cursor.execute(f'ALTER TABLE "{name}" DROP CONSTRAINT "{constraint}"')
            cursor.execute(f'ALTER TABLE "{name}" RENAME TO "{target}"')
            cursor.execute(
                f'ALTER TABLE "{archive}" ATTACH PARTITION "{target}" FOR VALUES FROM (%s) TO (%s)',
                [start, end],
            )
            result.archived.append(target)

        for name, start in _monthly_partitions(cursor, archive):
            if add_months(start, 1) > drop_cutoff:
                continue
            cursor.execute(f'ALTER TABLE "{archive}" DETACH PARTITION "{name}"')
            cursor.execute(f'DROP TABLE "{name}"')
            result.dropped.append(name)
    return result


def run_retention(now=None, policies=None):
    """Apply every enabled policy (or the given ones), recording the outcome on each."""
    if policies is None:
        policies = RetentionPolicy.objects.filter(is_enabled=True)
    outcomes = {}
    for policy in policies:
        ran_at = now or datetime.now(UTC)
        try:
            with transaction.atomic():
                result = apply_retention(policy, now=now)
            policy.last_result, policy.last_error = result.summary(), ""
            outcomes[policy.table_name] = result
        except Exception as exc:  # recorded for the admin panel, then re-raised below
            policy.last_result, policy.last_error = "", f"{type(exc).__name__}: {exc}"
            outcomes[policy.table_name] = exc
        policy.last_run_at = ran_at
        policy.save(update_fields=["last_run_at", "last_result", "last_error"])
    failures = [exc for exc in outcomes.values() if isinstance(exc, Exception)]
    if failures:
        raise failures[0]
    return outcomes
