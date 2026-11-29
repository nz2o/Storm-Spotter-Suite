"""Dev convenience: select DEV_SEED_CWA as the primary office if none is selected yet.

No-op when DEV_SEED_CWA is unset (production), when an office is already selected, or
when NWS_USER_AGENT isn't set (the office is validated live against api.weather.gov).
"""

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.alerts.models import Office
from apps.alerts.nws import NWSClient, NWSNotConfigured
from apps.alerts.offices import add_office


class Command(BaseCommand):
    help = "Select DEV_SEED_CWA as primary office if no office is selected (dev only)."

    def handle(self, *args, **options):
        code = settings.DEV_SEED_CWA
        if not code:
            return
        if Office.objects.filter(is_selected=True).exists():
            self.stdout.write("seed_dev_cwa: an office is already selected; nothing to do.")
            return
        try:
            client = NWSClient()
        except NWSNotConfigured:
            self.stdout.write("seed_dev_cwa: NWS_USER_AGENT not set; skipping.")
            return
        with transaction.atomic():
            office = add_office(code, client)
            office.is_selected = True
            office.is_primary = True
            office.save(update_fields=["is_selected", "is_primary"])
        self.stdout.write(f"seed_dev_cwa: selected {office.code} ({office.name}) as primary.")
