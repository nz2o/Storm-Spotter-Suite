from django.core.management.base import BaseCommand, CommandError

from apps.core import zipcodes


class Command(BaseCommand):
    help = "Load US ZIP code centres from the Census ZCTA Gazetteer file (FR-86)."

    def add_arguments(self, parser):
        parser.add_argument("--url", help="Another Gazetteer ZCTA zip URL (default: settings).")
        parser.add_argument("--file", help="A downloaded Gazetteer ZCTA zip file instead.")

    def handle(self, *args, **options):
        data = None
        if options.get("file"):
            with open(options["file"], "rb") as f:
                data = f.read()
        try:
            count = zipcodes.load(url=options.get("url"), data=data)
        except zipcodes.ZipLoadError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Loaded {count} ZIP code centres.")
