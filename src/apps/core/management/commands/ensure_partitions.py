from django.core.management.base import BaseCommand

from apps.core.partitions import ensure_monthly_partitions


class Command(BaseCommand):
    help = "Create monthly partitions for the partitioned log tables (current month + N ahead)."

    def add_arguments(self, parser):
        parser.add_argument("--months-ahead", type=int, default=3)

    def handle(self, *args, months_ahead, **options):
        result = ensure_monthly_partitions(months_ahead=months_ahead)
        for name in result.created:
            self.stdout.write(f"ensure_partitions: created {name}")
        created, existing = len(result.created), len(result.existing)
        self.stdout.write(f"ensure_partitions: {created} created, {existing} already present.")
