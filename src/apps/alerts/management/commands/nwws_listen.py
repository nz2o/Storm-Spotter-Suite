"""Run the NWWS-OI listener (the `nwws` compose service). See apps.alerts.nwws_listener."""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Stay connected to NWWS-OI and ingest warnings from the selected CWAs."

    def handle(self, *args, **options):
        from apps.alerts.nwws_listener import run

        run()
