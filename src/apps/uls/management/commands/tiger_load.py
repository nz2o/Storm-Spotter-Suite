"""Load the local TIGER geocoder's data from the command line, the same as Config → FCC ULS
Data → Local TIGER geocoder → Load: `manage tiger_load` (the chosen states), or name them:
`manage tiger_load TN KY`; `--reload` loads them again (a new TIGER year)."""

from django.core.management.base import BaseCommand, CommandError

from apps.uls import config, jobs, tiger


class Command(BaseCommand):
    help = "Load TIGER/Line data for the local geocoder."

    def add_arguments(self, parser):
        parser.add_argument("states", nargs="*", help="State codes (default: the chosen ones)")
        parser.add_argument("--reload", action="store_true")

    def handle(self, *args, states=(), reload=False, **options):
        if not tiger.installed():
            raise CommandError("The TIGER component isn't installed (COMPOSE_PROFILES=tiger).")
        if states:
            wanted = [s.upper() for s in states]
            bad = [s for s in wanted if s not in config.STATE_CODES]
            if bad:
                raise CommandError(f"Not state codes: {', '.join(bad)}")
            try:
                out = tiger.load(wanted, reload=reload)
            except tiger.TigerError as exc:
                raise CommandError(str(exc)) from exc
            if out["loaded"]:
                jobs.retry_for_tiger(out["loaded"])
        else:
            try:
                out = jobs.load_tiger(reload=reload)
            except (jobs.Busy, tiger.TigerError) as exc:
                raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"tiger_load: loaded {', '.join(out['loaded']) or 'nothing new'}"
            f"{'; skipped ' + ', '.join(out['skipped']) if out['skipped'] else ''}."
        )
