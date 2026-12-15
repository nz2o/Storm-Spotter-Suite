"""`aprs-migrate`: create the APRS database if it's missing, with PostGIS, then migrate and
create the hourly partitions. Connects to the server's `postgres` database to create it."""

import psycopg
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from psycopg import sql


class Command(BaseCommand):
    help = "Create the APRS monitor database if needed, migrate, create partitions."

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        params = {
            "host": db["HOST"],
            "port": db["PORT"],
            "user": db["USER"],
            "password": db["PASSWORD"],
        }
        with psycopg.connect(dbname="postgres", autocommit=True, **params) as conn:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", [db["NAME"]]
            ).fetchone()
            if not exists:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db["NAME"])))
                self.stdout.write(f"aprs_prepare: created database {db['NAME']}")
        with psycopg.connect(dbname=db["NAME"], autocommit=True, **params) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")
        call_command("migrate", interactive=False)
        from apps.aprsmon import partitions

        created = partitions.ensure()
        self.stdout.write(f"aprs_prepare: {len(created)} partitions created.")
