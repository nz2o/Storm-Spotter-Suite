"""`aprs-migrate`: create the APRS database if it's missing, with PostGIS, then migrate and
create the hourly partitions. Connects to the server's `postgres` database to create it.

--if-needed (aprs-api and aprs-listen at start): only if the database exists and has
unapplied migrations, holding the migrate lock (spotter/automigrate.py), so an image
upgrade of those containers alone doesn't run new code against old tables."""

import psycopg
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from psycopg import sql

from apps.aprsmon import keys
from spotter.automigrate import run_if_needed


class Command(BaseCommand):
    help = "Create the APRS monitor database if needed, migrate, create partitions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--if-needed", action="store_true", help="Only if migrations are unapplied."
        )

    def handle(self, *args, if_needed, **options):
        if if_needed and self._exists():
            run_if_needed(self._prepare, self.stdout.write)
            return
        self._create()
        self._prepare()

    def _params(self):
        db = settings.DATABASES["default"]
        return db["NAME"], {
            "host": db["HOST"],
            "port": db["PORT"],
            "user": db["USER"],
            "password": db["PASSWORD"],
        }

    def _exists(self):
        name, params = self._params()
        with psycopg.connect(dbname="postgres", autocommit=True, **params) as conn:
            found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name])
            return found.fetchone() is not None

    def _create(self):
        name, params = self._params()
        if not self._exists():
            with psycopg.connect(dbname="postgres", autocommit=True, **params) as conn:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            self.stdout.write(f"aprs_prepare: created database {name}")
        with psycopg.connect(dbname=name, autocommit=True, **params) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    def _prepare(self):
        call_command("migrate", interactive=False)
        from apps.aprsmon import partitions

        created = partitions.ensure()
        self.stdout.write(f"aprs_prepare: {len(created)} partitions created.")
        _hand_over_tables(self.stdout.write)
        from spotter import keyfiles

        if ensure_local_site(keyfiles.secret_key()):
            self.stdout.write(f"aprs_prepare: site {keys.LOCAL_SITE!r} ready for this stack.")


def _hand_over_tables(say):
    """aprs-migrate runs as the database's superuser (it may create the database): give the
    tables to the app's own login, which the monitor's services use, once that exists."""
    from django.conf import settings

    from spotter import keyfiles

    db = settings.DATABASES["default"]
    if not keyfiles.app_db_password() or db["USER"] != settings.DB_OWNER_USER:
        return
    from apps.core import dbroles

    try:
        moved = dbroles.adopt(db["NAME"])
    except dbroles.RoleError as exc:
        say(f"aprs_prepare: {exc}")
        return
    if moved:
        say(f"aprs_prepare: {dbroles.APP_ROLE} now owns {moved} more tables.")


def ensure_local_site(secret_key):
    """In the stack (the app's env file, so DJANGO_SECRET_KEY is set): register the key the
    app derives from it, updating it if the secret key changed. Elsewhere: nothing."""
    if not secret_key:
        return False
    from apps.aprsmon.models import Site

    key = keys.local_key(secret_key)
    Site.objects.update_or_create(
        name=keys.LOCAL_SITE, defaults={"key_hash": keys.hash_key(key), "key_prefix": key[:12]}
    )
    return True
