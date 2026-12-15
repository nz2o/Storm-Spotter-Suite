from django.core.management.base import BaseCommand

from apps.aprsmon.models import Site


class Command(BaseCommand):
    help = "List the sites using this monitor."

    def handle(self, *args, **options):
        for s in Site.objects.order_by("name"):
            area = "area set" if s.area else "no area yet"
            seen = s.last_seen_at.isoformat() if s.last_seen_at else "never"
            self.stdout.write(f"{s.name}\t{s.key_prefix}…\t{area}\tlast seen {seen}")
