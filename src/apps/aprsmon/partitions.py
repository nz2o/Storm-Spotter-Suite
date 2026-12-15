"""Hourly UNLOGGED partitions of aprsmon_position (FR-170).

Created a few hours ahead by the listener's housekeeping (and by `aprs-migrate`); hours older
than the retention period are dropped whole, so nothing is deleted row by row and there is
nothing to vacuum. No DEFAULT partition: an insert for an hour without one fails, and the
listener creates the partitions and retries.
"""

import re
from datetime import UTC, datetime, timedelta

from django.db import connection

PARENT = "aprsmon_position"
NAME = re.compile(rf"^{PARENT}_p(\d{{10}})$")


def hour_start(dt):
    return dt.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def name_for(start):
    return f"{PARENT}_p{start:%Y%m%d%H}"


def existing():
    """{partition name: hour start} for the partitions attached to the parent."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = %s",
            [PARENT],
        )
        out = {}
        for (name,) in cur.fetchall():
            m = NAME.match(name)
            if m:
                out[name] = datetime.strptime(m.group(1), "%Y%m%d%H").replace(tzinfo=UTC)
        return out


def ensure(now=None, hours_ahead=3):
    """Create this hour's partition and the next few. Returns the names created."""
    first = hour_start(now or datetime.now(UTC))
    have = existing()
    created = []
    with connection.cursor() as cur:
        for n in range(hours_ahead + 1):
            start = first + timedelta(hours=n)
            name = name_for(start)
            if name in have:
                continue
            # The name comes from a timestamp format, never from input.
            cur.execute(
                f'CREATE UNLOGGED TABLE IF NOT EXISTS "{name}" PARTITION OF {PARENT} '  # noqa: S608
                "FOR VALUES FROM (%s) TO (%s)",
                [start, start + timedelta(hours=1)],
            )
            created.append(name)
    return created


def drop_before(cutoff):
    """Drop every partition whose hour ended at or before cutoff. Returns the names dropped."""
    dropped = []
    with connection.cursor() as cur:
        for name, start in sorted(existing().items(), key=lambda kv: kv[1]):
            if start + timedelta(hours=1) <= cutoff:
                cur.execute(f'DROP TABLE IF EXISTS "{name}"')
                dropped.append(name)
    return dropped


def drop_all():
    return drop_before(datetime.max.replace(tzinfo=UTC) - timedelta(hours=2))
