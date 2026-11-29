"""Monthly range-partition maintenance for the append-only log tables.

Each partitioned table has a DEFAULT partition as a safety net. ensure_monthly_partitions()
creates the current month plus `months_ahead` future months, so rows normally land in a
proper monthly partition. Run at every deploy (migrate service) and daily (Celery beat).

Postgres refuses to create a monthly partition if the DEFAULT partition already holds rows
in that month's range; that is reported as an error rather than silently skipped.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import connection

# (table, partition key column)
PARTITIONED_TABLES = [
    ("accounts_login_event", "occurred_at"),
    ("alerts_alert_version", "sent_at"),
    ("slack_post", "posted_at"),
]


@dataclass
class PartitionResult:
    created: list[str]
    existing: list[str]


def _month_start(year, month):
    return datetime(year, month, 1, tzinfo=UTC)


def _add_months(dt, n):
    index = dt.year * 12 + (dt.month - 1) + n
    return _month_start(index // 12, index % 12 + 1)


def partition_name(table, month_start):
    return f"{table}_p{month_start:%Y%m}"


def ensure_monthly_partitions(months_ahead=3, now=None):
    now = now or datetime.now(UTC)
    first = _month_start(now.year, now.month)
    result = PartitionResult(created=[], existing=[])
    with connection.cursor() as cursor:
        for table, _column in PARTITIONED_TABLES:
            for offset in range(months_ahead + 1):
                start = _add_months(first, offset)
                end = _add_months(start, 1)
                name = partition_name(table, start)
                cursor.execute("SELECT to_regclass(%s)", [name])
                if cursor.fetchone()[0] is not None:
                    result.existing.append(name)
                    continue
                # Identifiers come from the fixed list above, never from user input.
                cursor.execute(
                    f'CREATE TABLE "{name}" PARTITION OF "{table}" '  # noqa: S608
                    "FOR VALUES FROM (%s) TO (%s)",
                    [start, end],
                )
                result.created.append(name)
    return result
