"""Apply unapplied migrations at container start, so a container updated on its own (a
Dockhand or Watchtower image upgrade, a restart after `docker pull`) never runs new code
against an old database. Used by `migrate_if_needed` (the app database) and
`aprs_prepare --if-needed` (the APRS monitor's).

A Postgres advisory lock lets only one container migrate at a time: the others wait for
it, then find nothing left to do. Checking takes a second and changes nothing."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor

# Session-level advisory lock key, "SSSM" (Storm Spotter Suite migrate). Locks are per
# database, so the app and APRS databases don't wait on each other.
LOCK_KEY = 0x5353_534D


def pending():
    """Migrations the code has that the database hasn't applied."""
    executor = MigrationExecutor(connection)
    return executor.migration_plan(executor.loader.graph.leaf_nodes())


def run_if_needed(steps, write, always=False):
    """Run `steps()` if migrations are pending (or `always`), holding the lock. Returns
    True if it ran them."""
    if not always and not pending():
        write("migrate_if_needed: database is up to date.")
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [LOCK_KEY])
    try:
        plan = pending()
        if not always and not plan:
            write("migrate_if_needed: another container already migrated.")
            return False
        if plan:
            write(f"migrate_if_needed: applying {len(plan)} migration(s).")
        steps()
        return True
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK_KEY])
