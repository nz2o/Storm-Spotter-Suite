"""Site settings kept in the database (owner request 2026-12-27: as few env variables as
possible), edited in Config → Site settings or with `manage.py config`.

Each entry in SETTINGS replaces one env variable. Its value lives in core_site_setting under
"conf.<NAME>", as a plain JSON row a DBA can read and change with SQL (secrets are encrypted
with FIELD_ENCRYPTION_KEY, and the row's description says what it is). Every change, from
the app or from SQL, is recorded in core_site_setting_history by a database trigger.

Which value counts, the env file's or the database's (owner decision: last modified wins):
  * Only one of them set: that one. Neither: the built-in default.
  * Both set: the newer one. The app keeps a fingerprint of each env value and when it was
    first seen (core_env_seen), so changing the env file makes it win again, and saving the
    setting in Config makes the database win.

Changes apply without a restart. A save bumps a version number in Redis; every process
checks it at most every CHECK_SECONDS (web and admin per request, the worker per task, the
listeners in their loops) and reloads. A change made with SQL sends no signal; it's picked up
within REREAD_SECONDS, and the database stamps its time so it counts as the newest value.
The middleware that would otherwise read a setting only at startup (CSRF trusted origins,
HSTS, local networks) reads it per request.

What stays in the env file: what's needed before the database can be reached, or to start
the containers at all (database and Redis logins, keys, ports and binds, sizes, paths,
DJANGO_DEBUG). See BOOTSTRAP_ONLY.
"""

import hashlib
import hmac
import logging
import os
import threading
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

PREFIX = "conf."
VERSION_KEY = "sss:conf:version"
CHECK_SECONDS = 2.0
# Changes made with SQL don't send the Redis signal: re-read the table this often anyway.
REREAD_SECONDS = 60.0

# Env variables that can't move into the database, and why (shown in Config and the docs).
BOOTSTRAP_ONLY = {
    "POSTGRES_DB / POSTGRES_USER / POSTGRES_PASSWORD / POSTGRES_HOST / POSTGRES_PORT": (
        "the database login: needed before the database can be read"
    ),
    "REDIS_URL": "the Redis login, which carries the settings' change signal",
    "DJANGO_SECRET_KEY / FIELD_ENCRYPTION_KEY": (
        "the keys that sign sessions and encrypt the secrets stored in the database"
    ),
    "HOST_PORT / PUBLIC_BIND / ADMIN_HOST_PORT / ADMIN_BIND": "Docker's published ports",
    "WEB_CONCURRENCY / CELERY_CONCURRENCY": "how many processes each container starts",
    "PG_UPGRADE_MODE / PG_AUTO_UPGRADE / AUTO_MIGRATE": "what containers do as they start",
    "DJANGO_DEBUG": "development only",
}


@dataclass(frozen=True)
class Setting:
    name: str  # the settings attribute (or, for email, the env name)
    env: str  # the env variable it replaces
    kind: str  # str, url, int, float, bool, list, choice
    group: str
    label: str
    help: str = ""
    secret: bool = False
    choices: tuple = ()
    attr: bool = True  # False: not a settings attribute of its own (applied by a hook)
    default: object = None  # only for attr=False entries
    minimum: float | None = None
    maximum: float | None = None

    @property
    def key(self):
        return PREFIX + self.name


GROUPS = [
    "Site and addresses",
    "Security",
    "Email",
    "NWS and data sources",
    "Maps and radar",
    "Geocoders and FCC",
    "Logging",
]

_S = Setting
SETTINGS = [
    # --- Site and addresses
    _S("PUBLIC_BASE_URL", "PUBLIC_BASE_URL", "url", GROUPS[0], "Public site address",
       "The address members use, e.g. https://spotter.example.org. Used for links in Slack "
       "posts and emails."),
    _S("ADMIN_BASE_URL", "ADMIN_BASE_URL", "url", GROUPS[0], "Admin site address",
       "Where the admin service is reached, e.g. https://spotter-admin.example.org. Used for "
       "the Admin panel link and sign-in callback addresses."),
    _S("ALLOWED_HOSTS", "DJANGO_ALLOWED_HOSTS", "list", GROUPS[0], "Allowed host names",
       "Host names this site answers to, comma separated. Requests for any other name are "
       "refused."),
    _S("CSRF_TRUSTED_ORIGINS", "DJANGO_CSRF_TRUSTED_ORIGINS", "list", GROUPS[0],
       "Trusted origins for forms",
       "Full origins (https://name) whose forms may post here, comma separated: normally "
       "the public and admin addresses."),
    _S("WEBAUTHN_RP_ID", "WEBAUTHN_RP_ID", "str", GROUPS[0], "Passkey domain",
       "A parent domain shared by the public and admin hosts (e.g. example.org), so one "
       "passkey works on both. Changing it later invalidates existing passkeys."),
    # --- Security
    _S("BEHIND_TLS_PROXY", "DJANGO_BEHIND_TLS_PROXY", "bool", GROUPS[1],
       "Behind an HTTPS reverse proxy",
       "On: trust the proxy's X-Forwarded-Proto header and send cookies over HTTPS only."),
    _S("TRUSTED_PROXY_COUNT", "DJANGO_TRUSTED_PROXY_COUNT", "int", GROUPS[1],
       "Proxies in front of the app",
       "How many of your proxies add to X-Forwarded-For (normally 1 behind the HTTPS proxy, "
       "0 without). Used to find each visitor's real address for sign-in limits.",
       minimum=0, maximum=5),
    _S("SECURE_HSTS_SECONDS", "DJANGO_HSTS_SECONDS", "int", GROUPS[1], "HSTS duration (seconds)",
       "Browsers that see it use HTTPS only for this long. Hard to take back; 0 = off (your "
       "proxy may send it already).", minimum=0, maximum=63072000),
    _S("SECURE_HSTS_INCLUDE_SUBDOMAINS", "DJANGO_HSTS_INCLUDE_SUBDOMAINS", "bool", GROUPS[1],
       "HSTS includes subdomains"),
    _S("CSP_MODE", "DJANGO_CSP", "choice", GROUPS[1], "Content Security Policy",
       "report: only report what it would block (Config → Status → Errors & warnings); "
       "enforce: block it; off: send nothing.", choices=("report", "enforce", "off")),
    _S("ALLOW_HTTP_FROM_LOCAL", "DJANGO_ALLOW_HTTP_FROM_LOCAL", "bool", GROUPS[1],
       "Allow plain HTTP from local networks",
       "Lets sign-in work over http:// from the networks below (unencrypted). For trusted "
       "lab networks only."),
    _S("LOCAL_NETWORKS", "DJANGO_LOCAL_NETWORKS", "networks", GROUPS[1], "Local networks",
       "Address ranges counted as local for the option above, comma separated."),
    # --- Email (Django's MAILERS is built from these: apply_email)
    _S("EMAIL_HOST", "EMAIL_HOST", "str", GROUPS[2], "SMTP server",
       "Without one, mail is only written to the log.", attr=False, default=""),
    _S("EMAIL_PORT", "EMAIL_PORT", "int", GROUPS[2], "SMTP port", attr=False, default=587,
       minimum=1, maximum=65535),
    _S("EMAIL_HOST_USER", "EMAIL_HOST_USER", "str", GROUPS[2], "SMTP username", attr=False,
       default=""),
    _S("EMAIL_HOST_PASSWORD", "EMAIL_HOST_PASSWORD", "str", GROUPS[2], "SMTP password",
       secret=True, attr=False, default=""),
    _S("EMAIL_USE_TLS", "EMAIL_USE_TLS", "bool", GROUPS[2], "Use STARTTLS", attr=False,
       default=True),
    _S("EMAIL_USE_SSL", "EMAIL_USE_SSL", "bool", GROUPS[2], "Use SSL/TLS from the start",
       "Port 465 usually; leave STARTTLS off then.", attr=False, default=False),
    _S("EMAIL_TIMEOUT", "EMAIL_TIMEOUT", "int", GROUPS[2], "SMTP timeout (seconds)",
       attr=False, default=30, minimum=1, maximum=300),
    _S("DEFAULT_FROM_EMAIL", "DEFAULT_FROM_EMAIL", "str", GROUPS[2], "From address",
       "e.g. Storm Spotter Suite <noreply@example.org>"),
    # --- NWS and data sources
    _S("NWS_USER_AGENT", "NWS_USER_AGENT", "str", GROUPS[3], "NWS User-Agent",
       "api.weather.gov requires a contact: e.g. storm-spotter-suite (you@example.org). "
       "Ingest is paused while it's empty."),
    _S("NWS_API_BASE", "NWS_API_BASE", "url", GROUPS[3], "api.weather.gov address"),
    _S("NWS_WEB_BASE", "NWS_WEB_BASE", "url", GROUPS[3], "weather.gov address"),
    _S("SPC_BASE_URL", "SPC_BASE_URL", "url", GROUPS[3], "SPC address"),
    _S("IEM_API_BASE", "IEM_API_BASE", "url", GROUPS[3], "Iowa Environmental Mesonet address"),
    _S("NWPS_API_BASE", "NWPS_API_BASE", "url", GROUPS[3], "NWPS (river gauges) API address"),
    _S("NWPS_WEB_BASE", "NWPS_WEB_BASE", "url", GROUPS[3], "NWPS website address"),
    _S("RELAY_DOWNTIME_MINUTES", "RELAY_DOWNTIME_MINUTES", "int", GROUPS[3],
       "Alert outage before re-baselining (minutes)",
       "After an alert-poll outage this long, changes from the outage aren't auto-posted.",
       minimum=1, maximum=1440),
    # --- Maps and radar
    _S("MAP_TILE_URL", "MAP_TILE_URL", "str", GROUPS[4], "Default base map tiles",
       "Tile URL template, e.g. https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
    _S("MAP_TILE_ATTRIBUTION", "MAP_TILE_ATTRIBUTION", "str", GROUPS[4], "Base map credit"),
    _S("MAP_TILE_URL_DARK", "MAP_TILE_URL_DARK", "str", GROUPS[4], "Dark base map tiles",
       "Empty: dark mode darkens the default tiles in the browser."),
    _S("MAP_TILE_ATTRIBUTION_DARK", "MAP_TILE_ATTRIBUTION_DARK", "str", GROUPS[4],
       "Dark base map credit"),
    _S("RADAR_TILE_BASE", "RADAR_TILE_BASE", "url", GROUPS[4], "IEM radar tiles"),
    _S("RADAR_INFO_BASE", "RADAR_INFO_BASE", "url", GROUPS[4], "IEM radar scan lists"),
    _S("RADAR_OPACITY", "RADAR_OPACITY", "float", GROUPS[4], "Radar opacity on Slack maps",
       "0 (invisible) to 1 (solid).", minimum=0, maximum=1),
    _S("RADAR_NOAA_WMS_BASE", "RADAR_NOAA_WMS_BASE", "url", GROUPS[4],
       "NOAA GeoServer (radar fallback)"),
    _S("LEVEL2_CHUNKS_BASE", "LEVEL2_CHUNKS_BASE", "url", GROUPS[4], "Level II real-time chunks"),
    _S("LEVEL2_ARCHIVE_BASE", "LEVEL2_ARCHIVE_BASE", "url", GROUPS[4], "Level II archive"),
    _S("LEVEL3_ARCHIVE_BASE", "LEVEL3_ARCHIVE_BASE", "url", GROUPS[4], "Level III archive"),
    # --- Geocoders and FCC
    _S("GEOCODER_CENSUS_URL", "GEOCODER_CENSUS_URL", "url", GROUPS[5], "US Census geocoder"),
    _S("GEOCODER_NOMINATIM_URL", "GEOCODER_NOMINATIM_URL", "url", GROUPS[5], "Nominatim geocoder"),
    _S("GEOCODER_GEOCODIO_URL", "GEOCODER_GEOCODIO_URL", "url", GROUPS[5], "Geocodio API"),
    _S("GEOCODER_GEOAPIFY_URL", "GEOCODER_GEOAPIFY_URL", "url", GROUPS[5], "Geoapify API"),
    _S("GEOCODER_PHOTON_URL", "GEOCODER_PHOTON_URL", "url", GROUPS[5], "Photon geocoder"),
    _S("ULS_BASE_URL", "ULS_BASE_URL", "url", GROUPS[5], "FCC ULS files",
       "The FCC's download folder, or a mirror with the same layout."),
    _S("ZIP_CENTROIDS_URL", "ZIP_CENTROIDS_URL", "url", GROUPS[5], "ZIP code centers file"),
    # --- Logging
    _S("LOG_LEVEL", "LOG_LEVEL", "choice", GROUPS[6], "Log level",
       choices=("DEBUG", "INFO", "WARNING", "ERROR"), attr=False, default="INFO"),
    _S("ERRORLOG_KEEP", "ERRORLOG_KEEP", "int", GROUPS[6], "Errors & warnings kept",
       "How many distinct messages Config → Status → Errors & warnings keeps.",
       minimum=50, maximum=5000),
]  # fmt: skip
BY_NAME = {s.name: s for s in SETTINGS}


class InvalidValue(ValueError):
    pass


def parse(setting, raw):
    """Text (an env value, a form field, the command line) -> the setting's typed value."""
    text = "" if raw is None else str(raw).strip()
    kind = setting.kind
    if kind == "bool":
        if text.lower() in {"1", "true", "yes", "on"}:
            return True
        if text.lower() in {"0", "false", "no", "off", ""}:
            return False
        raise InvalidValue(f"{setting.name}: expected yes or no, got {text!r}")
    if kind in ("int", "float"):
        try:
            value = int(text) if kind == "int" else float(text)
        except ValueError:
            raise InvalidValue(f"{setting.name}: expected a number, got {text!r}") from None
        if setting.minimum is not None and value < setting.minimum:
            raise InvalidValue(f"{setting.name}: at least {setting.minimum}")
        if setting.maximum is not None and value > setting.maximum:
            raise InvalidValue(f"{setting.name}: at most {setting.maximum}")
        return value
    if kind in ("list", "networks"):
        items = [item.strip() for item in text.split(",") if item.strip()]
        if kind == "networks":
            from ipaddress import ip_network

            for item in items:
                try:
                    ip_network(item, strict=False)
                except ValueError:
                    raise InvalidValue(f"{setting.name}: {item!r} isn't an address range") from None
        return items
    if kind == "choice":
        if text not in setting.choices:
            raise InvalidValue(f"{setting.name}: one of {', '.join(setting.choices)}")
        return text
    if kind == "url":
        text = text.rstrip("/")
        if text and not text.startswith(("https://", "http://")):
            raise InvalidValue(f"{setting.name}: must start with https:// or http://")
        return text
    return text


def show(setting, value):
    """Typed value -> the text a form or the command line shows."""
    if setting.kind == "bool":
        return "yes" if value else "no"
    if setting.kind in ("list", "networks"):
        return ", ".join(value or [])
    return "" if value is None else str(value)


# --- per-process state ------------------------------------------------------------------

_lock = threading.Lock()
_state = {"version": None, "checked": 0.0, "boot": None, "sources": {}}


def _boot_values():
    """What the env file (or the built-in default) gives each setting in this process,
    taken before anything from the database is applied."""
    boot = {}
    for s in SETTINGS:
        if s.attr:
            boot[s.name] = getattr(settings, s.name)
        else:
            raw = os.environ.get(s.env)
            boot[s.name] = s.default if raw is None or raw == "" else _parse_or(s, raw)
    return boot


def _parse_or(setting, raw):
    try:
        return parse(setting, raw)
    except InvalidValue:
        logger.warning("Ignoring the env value of %s: %r isn't valid", setting.env, raw)
        return setting.default


def env_value(setting):
    """The env file's value as text, or None when it isn't set (empty counts as unset)."""
    raw = os.environ.get(setting.env)
    return raw if raw not in (None, "") else None


def _fingerprint(setting, raw):
    # Keyed, so a fingerprint of a secret says nothing about it.
    return hmac.new(
        settings.SECRET_KEY.encode(), f"{setting.env}={raw}".encode(), hashlib.sha256
    ).hexdigest()


def _record_env(now):
    """Note when each env value was first seen (a changed value counts as new)."""
    from .models import EnvSeen

    present = {}
    for s in SETTINGS:
        raw = env_value(s)
        if raw is not None:
            present[s.env] = _fingerprint(s, raw)
    seen = {row.name: row for row in EnvSeen.objects.filter(name__in=list(present))}
    for name, fingerprint in present.items():
        row = seen.get(name)
        if row is None:
            EnvSeen.objects.get_or_create(
                name=name, defaults={"fingerprint": fingerprint, "first_seen_at": now}
            )
        elif row.fingerprint != fingerprint:
            EnvSeen.objects.filter(name=name).exclude(fingerprint=fingerprint).update(
                fingerprint=fingerprint, first_seen_at=now
            )
    return {row.name: row.first_seen_at for row in EnvSeen.objects.filter(name__in=list(present))}


def _stored():
    """{name: (value, updated_at)} from core_site_setting, secrets decrypted."""
    from .crypto import SecretUnavailable, decrypt
    from .models import SiteSetting

    out = {}
    for row in SiteSetting.objects.filter(key__startswith=PREFIX):
        setting = BY_NAME.get(row.key[len(PREFIX) :])
        if setting is None:
            continue
        value = row.value
        if setting.secret:
            try:
                value = decrypt(value or "")
            except SecretUnavailable:
                logger.warning("%s can't be decrypted; using the env file's value", row.key)
                continue
        out[setting.name] = (value, row.updated_at)
    return out


def resolve(boot, stored, env_seen):
    """{name: (value, source)}; source is "env", "database" or "default"."""
    out = {}
    for s in SETTINGS:
        in_env = env_value(s) is not None
        row = stored.get(s.name)
        if row is not None and (
            not in_env or env_seen.get(s.env) is None or row[1] > env_seen[s.env]
        ):
            out[s.name] = (row[0], "database")
        else:
            out[s.name] = (boot[s.name], "env" if in_env else "default")
    return out


def _apply(values):
    for s in SETTINGS:
        if s.attr:
            setattr(settings, s.name, values[s.name])
    apply_derived(values)


def apply_derived(values):
    """Settings built from others (they're fixed at import in settings/base.py)."""
    behind = values["BEHIND_TLS_PROXY"]
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if behind else None
    settings.SESSION_COOKIE_SECURE = behind
    settings.CSRF_COOKIE_SECURE = behind
    settings.ACCOUNT_DEFAULT_HTTP_PROTOCOL = "https" if behind else "http"
    settings.ALLAUTH_TRUSTED_PROXY_COUNT = values["TRUSTED_PROXY_COUNT"]
    policy = getattr(settings, "CSP_POLICY", None)
    if policy is not None:
        mode = values["CSP_MODE"]
        settings.SECURE_CSP = policy if mode == "enforce" else {}
        settings.SECURE_CSP_REPORT_ONLY = policy if mode == "report" else {}
    apply_email(values)
    logging.getLogger().setLevel(values["LOG_LEVEL"])


def apply_email(values):
    host = values["EMAIL_HOST"]
    settings.EMAIL_CONFIGURED = bool(host)
    settings.MFA_ALLOW_UNVERIFIED_EMAIL = not host
    settings.DEFAULT_FROM_EMAIL = values["DEFAULT_FROM_EMAIL"] or "storm-spotter-suite@localhost"
    if host:
        backend = {
            "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "OPTIONS": {
                "host": host,
                "port": values["EMAIL_PORT"],
                "username": values["EMAIL_HOST_USER"],
                "password": values["EMAIL_HOST_PASSWORD"],
                "use_tls": values["EMAIL_USE_TLS"],
                "use_ssl": values["EMAIL_USE_SSL"],
                "timeout": values["EMAIL_TIMEOUT"],
            },
        }
    else:
        backend = {"BACKEND": "django.core.mail.backends.console.EmailBackend"}
    settings.MAILERS = {"default": backend}  # Django reads it on every send


def _redis():
    import redis

    return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=1, socket_connect_timeout=1)


def _version():
    try:
        value = _redis().get(VERSION_KEY)
    except Exception:  # noqa: BLE001  Redis down: keep what's applied
        return None
    return value.decode() if value else "0"


def bump():
    """Tell every process to reload (after a save)."""
    try:
        _redis().incr(VERSION_KEY)
    except Exception:  # noqa: BLE001
        logger.warning(
            "Couldn't signal the settings change through Redis; other services "
            "pick it up when Redis is back",
            exc_info=True,
        )


def enabled():
    return getattr(settings, "CONF_FROM_DB", True)


def load(force=False):
    """Read the database and apply what wins. Safe to call often (cheap when unchanged)."""
    if not enabled():
        return
    now_mono = time.monotonic()
    if not force and now_mono - _state["checked"] < CHECK_SECONDS and _state["boot"] is not None:
        return
    with _lock:
        _state["checked"] = now_mono
        version = _version()
        stale = now_mono - _state.get("read", -1e9) > REREAD_SECONDS
        if not force and not stale and _state["boot"] is not None and version == _state["version"]:
            return
        if _state["boot"] is None:
            _state["boot"] = _boot_values()
        try:
            env_seen = _record_env(timezone.now())
            values = resolve(_state["boot"], _stored(), env_seen)
        except Exception:  # noqa: BLE001  e.g. before migrations: env and defaults stand
            if now_mono - _state.get("warned", -1e9) > 300:
                _state["warned"] = now_mono
                logger.warning(
                    "Couldn't read the site settings from the database; using the "
                    "env file's values",
                    exc_info=True,
                )
            return
        _apply({name: value for name, (value, _source) in values.items()})
        _state["sources"] = {name: source for name, (_value, source) in values.items()}
        _state["version"] = version
        _state["read"] = now_mono


def current():
    """[(setting, value, source)] as this process has them, for Config and the CLI."""
    if enabled():
        load(force=True)
    boot = _state["boot"] or _boot_values()
    values = resolve(boot, _stored(), _env_seen_now())
    return [(s, values[s.name][0], values[s.name][1]) for s in SETTINGS]


def _env_seen_now():
    from .models import EnvSeen

    return dict(EnvSeen.objects.values_list("name", "first_seen_at"))


def save(name, value, user=None):
    """Store a typed value in the database (it then wins over the env file)."""
    from .crypto import encrypt
    from .models import SiteSetting

    setting = BY_NAME[name]
    stored = encrypt(value) if setting.secret and value else value
    with transaction.atomic():
        _tag_change(user)
        SiteSetting.objects.update_or_create(
            key=setting.key,
            defaults={
                "value": stored,
                "is_secret": setting.secret,
                "updated_by": user,
                "description": describe(setting),
            },
        )
    _after_change()


def unset(name, user=None):
    """Remove the database value: the env file's value (or the default) applies again."""
    from .models import SiteSetting

    with transaction.atomic():
        _tag_change(user)
        deleted, _ = SiteSetting.objects.filter(key=BY_NAME[name].key).delete()
    _after_change()
    return bool(deleted)


def _tag_change(user):
    """Name the app user in the history row the trigger writes."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('sss.app_user', %s, true)", [str(user.pk) if user else ""]
        )


def _after_change():
    def done():
        bump()
        load(force=True)

    transaction.on_commit(done)


def describe(setting):
    text = f"{setting.label} (replaces env {setting.env}; {setting.kind})"
    if setting.secret:
        text += "; encrypted with FIELD_ENCRYPTION_KEY: set it in Config or `manage.py config`"
    if setting.help:
        text += f". {setting.help}"
    return text
