"""Record new versions of the policy documents whose text changed (runs on deploy)."""

from django.core.management.base import BaseCommand

from apps.accounts.policies import sync_policies


class Command(BaseCommand):
    help = "Sync docs/<policy>.md into accounts_policy_document (new version on change)."

    def handle(self, *args, **options):
        for slug, result in sync_policies().items():
            self.stdout.write(f"{slug}: {result}")
