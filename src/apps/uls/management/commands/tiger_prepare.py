"""`tiger-setup` (COMPOSE_PROFILES=tiger): create the local TIGER geocoder's database if it's
missing, with its extensions and loader settings. Loading the data is done from Config →
FCC ULS Data (or `manage tiger_load`)."""

from django.core.management.base import BaseCommand, CommandError

from apps.uls import tiger


class Command(BaseCommand):
    help = "Set up the local TIGER geocoder's database (the TIGER component)."

    def handle(self, *args, **options):
        if not tiger.installed():
            self.stdout.write("tiger_prepare: the TIGER component isn't installed; nothing to do.")
            return
        try:
            tiger.prepare()
        except tiger.TigerError as exc:
            raise CommandError(str(exc)) from exc
        from apps.core import dbroles

        try:
            dbroles.grant_tiger_read()  # the app's own login may geocode with it
        except dbroles.RoleError as exc:
            self.stdout.write(f"tiger_prepare: {exc}")
        self.stdout.write(f"tiger_prepare: database ready (TIGER {tiger.year()}).")
