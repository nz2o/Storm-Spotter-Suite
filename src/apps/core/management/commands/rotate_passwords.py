"""New database and Redis passwords for a stack using generated ones (spotter.keyfiles):

    docker compose -p <project> -f docker-compose.deploy.yml run --rm keys keys rotate

Run while the stack is up. It sets the new Postgres password on the app's login and the new
Redis password on the running Redis, then writes both to the keys volume. Connections already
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
                if not env_pg:
                    raise CommandError("POSTGRES_PASSWORD isn't in the env file: nothing to adopt.")
                dbroles.set_app_password(keyfiles.read("postgres-password"))
                self.stdout.write(
                    "The database login now uses the generated password. Remove "
                    "POSTGRES_PASSWORD from the env file and redeploy now."
                )
            elif env_pg:
                self.stdout.write(
                    "Postgres: the env file sets POSTGRES_PASSWORD; change it there "
                    "(or use --adopt)."
                )
            else:
                password = dbroles.new_password()
                dbroles.set_app_password(password)
                keyfiles.replace("postgres-password", password)
                self.stdout.write("Postgres: new password set and saved.")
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
