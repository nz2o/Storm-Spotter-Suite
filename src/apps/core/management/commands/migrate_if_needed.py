"""Every app container runs this before it starts (docker/entrypoint.sh), and the one-shot
`migrate` service runs it with --always: migrations, partitions and policy documents, only
if any migration is unapplied. See spotter/automigrate.py. AUTO_MIGRATE=false in the env
file makes the entrypoint skip it, leaving migrations to the `migrate` service alone."""

from django.core.management import call_command
from django.core.management.base import BaseCommand

from spotter.automigrate import run_if_needed


def deploy_steps():
    call_command("migrate", interactive=False)
    call_command("ensure_partitions")
    # Policy documents users agree to (FR-103): new version when the text changed.
    call_command("sync_policies")


class Command(BaseCommand):
    help = "Apply migrations (and the deploy steps) only if any are unapplied."

    def add_arguments(self, parser):
        parser.add_argument(
            "--always", action="store_true", help="Run the steps even if nothing is pending."
        )

    def handle(self, *args, always, **options):
        run_if_needed(deploy_steps, self.stdout.write, always=always)
