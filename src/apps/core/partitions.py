"""Monthly range partitions for the append-only log tables.

There is no DEFAULT partition (DBA decision): an insert for a month with no partition
fails loudly. To make that a non-event, partitions are created ahead of time:
  - on every deploy (the `migrate` service runs `manage.py ensure_partitions`),
  - daily via Celery beat (apps.core.tasks.ensure_partitions),
  - always for the current month plus PARTITION_MONTHS_AHEAD (default 3) future months,
and /healthz reports an error if the current or next month's partition is missing, so a
lapse shows up in Docker health and fails the CI deploy long before inserts would fail.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from django.conf import settings
from django.db import connection

# (live table, partition key column). Archive tables are "<table>_archive".
PARTITIONED_TABLES = [
    ("accounts_login_event", "occurred_at"),
    ("slack_post", "posted_at"),
]


@dataclass
class PartitionResult:
    created: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)


def month_start(dt):
    return datetime(dt.year, dt.month, 1, tzinfo=UTC)


def add_months(dt, n):
    index = dt.year * 12 + (dt.month - 1) + n
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)


def partition_name(table, start):
    return f"{table}_p{start:%Y%m}"


# A partition counts only if it is attached to its parent (a detached table doesn't).
_ATTACHED_SQL = (
    "SELECT 1 FROM pg_inherits i "
    "JOIN pg_class c ON c.oid = i.inhrelid "
    "JOIN pg_class p ON p.oid = i.inhparent "
    "WHERE c.relname = %s AND p.relname = %s"
)


def ensure_monthly_partitions(months_ahead=None, now=None):
    months_ahead = settings.PARTITION_MONTHS_AHEAD if months_ahead is None else months_ahead
    first = month_start(now or datetime.now(UTC))
    result = PartitionResult()
    with connection.cursor() as cursor:
        for table, _column in PARTITIONED_TABLES:
            for offset in range(months_ahead + 1):
                start = add_months(first, offset)
                name = partition_name(table, start)
                cursor.execute(_ATTACHED_SQL, [name, table])
                if cursor.fetchone() is not None:
                    result.existing.append(name)
                    continue
                # Identifiers come from the fixed list above, never from user input.
                cursor.execute(
                    f'CREATE TABLE "{name}" PARTITION OF "{table}" '  # noqa: S608
                    "FOR VALUES FROM (%s) TO (%s)",
                    [start, add_months(start, 1)],
                )
                result.created.append(name)
    return result


def missing_partitions(now=None, months=2):
    """Partitions for the current month and the next (months-1) not attached to their table."""
    first = month_start(now or datetime.now(UTC))
    wanted = [
        (partition_name(table, add_months(first, offset)), table)
        for table, _ in PARTITIONED_TABLES
        for offset in range(months)
    ]
    missing = []
    with connection.cursor() as cursor:
        for name, table in wanted:
            cursor.execute(_ATTACHED_SQL, [name, table])
            if cursor.fetchone() is None:
                missing.append(name)
    return missing
