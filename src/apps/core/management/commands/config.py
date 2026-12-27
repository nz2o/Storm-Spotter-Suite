"""Site settings from the host shell (apps.core.conf), for administrators and DBAs:

    manage.py config list [--group TEXT]     every setting, its value and where it comes from
    manage.py config get NAME                one setting
    manage.py config set NAME VALUE          store it in the database (wins over the env file)
    manage.py config set NAME --prompt       ask for it without echo (for secrets)
    manage.py config unset NAME              remove the database value (env/default applies)
    manage.py config history [NAME] [-n 20]  recent changes, from the app and from SQL

In the stack: `docker compose exec admin entrypoint manage config list`. Secrets are shown
as *** (never printed) and stored encrypted. Running services apply a change within seconds.
"""

import getpass

from django.core.management.base import BaseCommand, CommandError

from apps.core import conf


class Command(BaseCommand):
    help = "List, read and change the site settings kept in the database."

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)
        listing = sub.add_parser("list")
        listing.add_argument("--group", default="")
        get = sub.add_parser("get")
        get.add_argument("name")
        setter = sub.add_parser("set")
        setter.add_argument("name")
        setter.add_argument("value", nargs="?")
        setter.add_argument("--prompt", action="store_true", help="Read the value without echo")
        unset = sub.add_parser("unset")
        unset.add_argument("name")
        history = sub.add_parser("history")
        history.add_argument("name", nargs="?")
        history.add_argument("-n", type=int, default=20)

    def handle(self, *args, action, **options):
        getattr(self, f"do_{action}")(**options)

    def _setting(self, name):
        setting = conf.BY_NAME.get(name.upper())
        if setting is None:
            by_env = {s.env: s for s in conf.SETTINGS}
            setting = by_env.get(name.upper())
        if setting is None:
            raise CommandError(f"No setting {name!r}; see `manage.py config list`.")
        return setting

    @staticmethod
    def _shown(setting, value):
        if setting.secret:
            return "***" if value else "(empty)"
        return conf.show(setting, value) or "(empty)"

    def do_list(self, group="", **_):
        for setting, value, source in conf.current():
            if group and group.lower() not in setting.group.lower():
                continue
            self.stdout.write(f"{setting.name:<32} {self._shown(setting, value):<50} [{source}]")

    def do_get(self, name, **_):
        setting = self._setting(name)
        for s, value, source in conf.current():
            if s is setting:
                self.stdout.write(f"{s.name} = {self._shown(s, value)}  [{source}]")
                self.stdout.write(f"  {s.label}; env {s.env}. {s.help}".rstrip())

    def do_set(self, name, value=None, prompt=False, **_):
        setting = self._setting(name)
        if prompt or value is None:
            value = getpass.getpass(f"{setting.name}: ")
        try:
            typed = conf.parse(setting, value)
        except conf.InvalidValue as exc:
            raise CommandError(str(exc)) from exc
        conf.save(setting.name, typed)
        self.stdout.write(f"{setting.name} saved: {self._shown(setting, typed)}")

    def do_unset(self, name, **_):
        setting = self._setting(name)
        if conf.unset(setting.name):
            self.stdout.write(f"{setting.name}: database value removed")
        else:
            self.stdout.write(f"{setting.name} had no database value")

    def do_history(self, name=None, n=20, **_):
        from django.utils import timezone

        from apps.core.models import SiteSettingHistory
        from apps.slack.blocks import site_zone

        rows = SiteSettingHistory.objects.all()
        if name:
            rows = rows.filter(key=self._setting(name).key)
        for row in rows[:n]:
            who = f"app user {row.app_user_id}" if row.app_user_id else f"db {row.db_user}"
            when = timezone.localtime(row.changed_at, site_zone())
            self.stdout.write(
                f"{when:%Y-%m-%d %H:%M:%S %Z}  {row.action:<6} {row.key:<40} "
                f"{row.old_value!r} -> {row.new_value!r}  ({who})"
            )
