"""Run the APRS-IS listener (the `aprs-listen` service). See apps.aprsmon.listen."""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Stay connected to APRS-IS (receive-only) and keep the sites' stations."

    def handle(self, *args, **options):
        from apps.aprsmon.listen import run

        run()
