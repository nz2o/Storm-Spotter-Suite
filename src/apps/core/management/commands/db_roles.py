"""The app's own database login (apps.core.dbroles.ensure_app_role). The `migrate`
service runs it first, as the database's superuser (SSS_DB_LOGIN=owner): it makes sss_app if
it's missing, hands it the app's tables and saves its password in the keys volume; the
migrations and every service after that use sss_app. Safe to run again."""

from django.core.management.base import BaseCommand

from apps.core import dbroles


class Command(BaseCommand):
    help = "Set up the app's own database login (not a superuser) and give it the app's tables."

    def handle(self, *args, **options):
        try:
            dbroles.ensure_app_role(self.stdout.write)
        except dbroles.RoleError as exc:
            self.stdout.write(f"db roles: {exc} The app keeps its current login.")
