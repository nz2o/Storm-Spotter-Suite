"""Run the FCC ULS jobs by hand (FR-24 to FR-26): what the hourly tick does, or one part.

manage.py uls_sync               # the hourly tick (only while turned on in Config)
manage.py uls_sync --full        # download and load the full file now
manage.py uls_sync --daily       # apply new daily change files now
manage.py uls_sync --geocode     # geocode what's due now
manage.py uls_sync --file l_amat.zip [--service gmrs] [--daily-file]
                                 # load a file downloaded elsewhere (the FCC refuses some
                                 # servers); the service and kind follow the file's name
"""

from django.core.management.base import BaseCommand, CommandError

from apps.uls import fcc, jobs, load, upload


class Command(BaseCommand):
    help = "Refresh FCC ULS amateur licenses and geocode them."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--full", action="store_true", help="Load the full file now.")
        group.add_argument("--daily", action="store_true", help="Apply new daily files now.")
        group.add_argument("--geocode", action="store_true", help="Geocode what's due now.")
        group.add_argument("--file", help="Load a ULS zip from disk instead of downloading.")
        parser.add_argument(
            "--daily-file", action="store_true", help="With --file: it's a daily change file."
        )
        parser.add_argument(
            "--service", choices=sorted(fcc.SERVICES), help="With --file: amateur or gmrs."
        )

    def handle(self, *args, **opts):
        try:
            if opts["file"]:
                service, full = upload.guess(opts["file"])
                service = opts["service"] or service or "amateur"
                full = not opts["daily_file"] if opts["daily_file"] or full is None else full
                counts = jobs.load_file(opts["file"], service, full)
                self.stdout.write(f"Loaded: {counts}")
            elif opts["full"] or opts["daily"] or opts["geocode"]:
                kind = "full" if opts["full"] else "daily" if opts["daily"] else "geocode"
                jobs.run_now(kind)
                self.stdout.write(f"{kind}: done (see Config → Map → FCC ULS Data).")
            else:
                jobs.tick()
                self.stdout.write("Tick done.")
        except (fcc.FccError, load.LoadError, jobs.Busy) as exc:
            raise CommandError(str(exc)) from exc
