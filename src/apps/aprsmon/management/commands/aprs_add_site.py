"""Add a site that may use this monitor and print its API key (shown once, only its hash
is kept). Put the key in that site's env file as APRS_MONITOR_KEY."""

from django.core.management.base import BaseCommand, CommandError

from apps.aprsmon.models import Site
from apps.aprsmon.views import hash_key, new_key


class Command(BaseCommand):
    help = "Add a site (e.g. example-site) and print its APRS_MONITOR_KEY."

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("--rotate", action="store_true", help="New key for an existing site")

    def handle(self, *args, name, rotate, **options):
        key = new_key()
        site = Site.objects.filter(name=name).first()
        if site and not rotate:
            raise CommandError(f"Site {name!r} exists; use --rotate for a new key.")
        if site is None:
            site = Site(name=name)
        site.key_hash, site.key_prefix = hash_key(key), key[:12]
        site.save()
        self.stdout.write(f"Site {name}: APRS_MONITOR_KEY={key}")
        self.stdout.write("This key isn't shown again; only its hash is kept.")
