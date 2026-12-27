"""New database and Redis passwords for a stack using generated ones (spotter.keyfiles):

    docker compose -p <project> -f docker-compose.deploy.yml run --rm keys keys rotate

Run while the stack is up. It sets new Postgres passwords on the app's own login (sss_app)
and the database's superuser, and a new Redis password on the running Redis, then writes
them to the keys volumes. Connections already
open keep working; restart the app services afterwards so new ones use the new passwords:

    docker compose -p <project> -f docker-compose.deploy.yml up -d --force-recreate

A password set in the env file (POSTGRES_PASSWORD, or a REDIS_URL with a password) isn't
generated, so it isn't rotated here: change it there. --adopt moves a stack from the env
file's POSTGRES_PASSWORD to the generated one: the database login gets the generated password,
then remove POSTGRES_PASSWORD from the env file and redeploy straight away (until then, new
database connections fail).
"""

import os

import redis
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core import dbroles
from spotter import keyfiles


class Command(BaseCommand):
    help = "Rotate the stack's generated database and Redis passwords."

    def add_arguments(self, parser):
        parser.add_argument(
            "--adopt",
            action="store_true",
            help="Switch from the env file's POSTGRES_PASSWORD to the generated one",
        )
        parser.add_argument("--only", choices=["postgres", "redis"], default="")

    def handle(self, *args, adopt=False, only="", **options):
        if os.geteuid() != 0:
            raise CommandError("Run it as the `keys` service (root), which can write the keys.")
        keyfiles.ensure(self.stdout.write)
        env_pg = bool(os.environ.get("POSTGRES_PASSWORD"))
        if only in ("", "postgres"):
            if adopt:
                self._adopt(env_pg)
            else:
                self._rotate_postgres(env_pg)
        if only in ("", "redis") and not adopt:
            env_url = os.environ.get("REDIS_URL", "redis://redis:6379/0")
            if keyfiles.read("redis-password") and keyfiles.redis_url(env_url) != env_url:
                password = dbroles.new_password()
                redis.Redis.from_url(settings.REDIS_URL).config_set("requirepass", password)
                keyfiles.replace("redis-password", password)
                keyfiles.ensure(self.stdout.write)  # rewrites redis.conf
                self.stdout.write("Redis: new password set and saved.")
            else:
                self.stdout.write("Redis: not using the generated password; nothing to rotate.")
        self.stdout.write("Now restart the app services (up -d --force-recreate).")

    def _adopt(self, env_pg):
        if not env_pg:
            raise CommandError("POSTGRES_PASSWORD isn't in the env file: nothing to adopt.")
        dbroles.set_role_password(dbroles.owner_user(), keyfiles.read("postgres-password"))
        self.stdout.write(
            "The database's superuser now uses the generated password. Remove "
            "POSTGRES_PASSWORD from the env file and redeploy now."
        )

    def _rotate_postgres(self, env_pg):
        if keyfiles.app_db_password():
            password = dbroles.new_password()
            dbroles.set_role_password(dbroles.APP_ROLE, password)
            keyfiles.replace("app-db-password", password)
            self.stdout.write(f"Postgres: new password for the app's login ({dbroles.APP_ROLE}).")
        if env_pg:
            self.stdout.write(
                "Postgres: the env file sets the superuser's POSTGRES_PASSWORD; change it there "
                "(or use --adopt)."
            )
            return
        password = dbroles.new_password()
        dbroles.set_role_password(dbroles.owner_user(), password)
        keyfiles.replace("postgres-password", password)
        self.stdout.write("Postgres: new password for the superuser, set and saved.")
