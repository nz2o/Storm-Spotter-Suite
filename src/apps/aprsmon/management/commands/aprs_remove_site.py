from django.core.management.base import BaseCommand, CommandError

from apps.aprsmon.models import Site


class Command(BaseCommand):
    help = "Remove a site: its key stops working and its counts are deleted."

    def add_arguments(self, parser):
        parser.add_argument("name")

    def handle(self, *args, name, **options):
        deleted, _ = Site.objects.filter(name=name).delete()
        if not deleted:
            raise CommandError(f"No site named {name!r}.")
        self.stdout.write(f"Removed {name}.")
