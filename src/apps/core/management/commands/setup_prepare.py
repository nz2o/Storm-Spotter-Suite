"""First-install setup code (apps.core.setup). The `migrate` service runs it after the
migrations: an install that's set up (or has a superuser) is left alone; otherwise a current
one-time code is made and printed. `--show` (the admin service as it starts) only repeats
the code while setup is open."""

from django.core.management.base import BaseCommand

from apps.core import setup


class Command(BaseCommand):
    help = "Make (or show) the one-time code for first-time setup, if the install needs it."

    def add_arguments(self, parser):
        parser.add_argument("--show", action="store_true", help="Only repeat a current code")

    def handle(self, *args, show=False, **options):
        if show:
            setup.show(self.stdout.write)
        else:
            setup.prepare(self.stdout.write)
