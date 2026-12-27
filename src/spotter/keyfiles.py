"""Generated keys and passwords for a stack (owner request 2026-12-27): nobody has to make
them up or keep them in the env file. No Django imports: the settings modules use it.

The `keys` service (entrypoint role "keys", run as root before anything else) creates each
file below in the stack's private volume (SSS_KEYS_DIR, /run/sss-keys) once, with random
contents, readable only by the service that needs it. Every other service mounts the
volume read-only. A value set in the env file still wins (existing stacks keep theirs).

    django-secret-key    app (10001)  signs sessions and links: DJANGO_SECRET_KEY
    field-encryption-key app          encrypts secrets in the database: FIELD_ENCRYPTION_KEY
    redis-password       app          Redis's password, added to REDIS_URL
    redis.conf           redis (999)  `requirepass` for redis-server
    app-db-password      app          the app's own database login (sss_app, not a superuser;
                                      written by the migrate service: apps.core.dbroles)
    setup-code           app          the first-install wizard's one-time code (written by
                                      the migrate service; see apps.core.setup)

The database's superuser password (POSTGRES_USER's) is kept apart, in a second volume
(SSS_DBKEYS_DIR, /run/sss-dbkeys) mounted only where it's needed (the database, migrate,
admin, worker, and the APRS and TIGER setup services), never in the public web service:

    postgres-password    app          Postgres takes it at first start (via
                                      docker/db/sss-db-entrypoint.sh): POSTGRES_PASSWORD
"""

import base64
import os
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

APP_UID = 10001
APP_ROLE = "sss_app"
REDIS_UID = 999
DIR = Path(os.environ.get("SSS_KEYS_DIR", "/run/sss-keys"))
DB_DIR = Path(os.environ.get("SSS_DBKEYS_DIR", "/run/sss-dbkeys"))
OWNER_FILES = {"postgres-password"}  # in DB_DIR


def path(name):
    """Where a key file is. The superuser's password is in DB_DIR where that's mounted (a
    stack from before the second volume keeps it in DIR)."""
    if name in OWNER_FILES and DB_DIR.is_dir():
        return DB_DIR / name
    return DIR / name


def read(name):
    """A key file's contents ("" when there's no such file or it can't be read)."""
    try:
        return path(name).read_text().strip()
    except OSError:
        return ""


def _env(name):
    return (os.environ.get(name) or "").strip()


def secret_key():
    return _env("DJANGO_SECRET_KEY") or read("django-secret-key")


def field_encryption_key():
    return _env("FIELD_ENCRYPTION_KEY") or read("field-encryption-key")


def postgres_password():
    """The database superuser's (POSTGRES_USER's) password, where this service may see it."""
    return os.environ.get("POSTGRES_PASSWORD") or read("postgres-password")


def app_db_password():
    """The app's own login's password, once the migrate service has set it up."""
    return read("app-db-password")


def separate_app_login():
    """DB_APP_LOGIN=false in the env file keeps every service on POSTGRES_USER."""
    return (os.environ.get("DB_APP_LOGIN") or "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def database_login(owner_user):
    """(user, password) for this process: the app's own login once it's set up, unless this
    is a step that needs the superuser (SSS_DB_LOGIN=owner: migrate's role step, keys rotate,
    the APRS and TIGER setup)."""
    password = app_db_password()
    if password and separate_app_login() and os.environ.get("SSS_DB_LOGIN") != "owner":
        return os.environ.get("POSTGRES_APP_USER") or APP_ROLE, password
    return owner_user, postgres_password()


def source(env_name, file_name):
    """Where a key comes from, for Config → Status: "env file", "generated" or "missing"."""
    if _env(env_name):
        return "env file"
    return "generated" if read(file_name) else "missing"


def redis_url(url):
    """Add the generated Redis password to the stack's own Redis URL (redis://redis:...),
    unless the URL carries a login already."""
    password = read("redis-password")
    if not password or not url:
        return url
    parts = urlsplit(url)
    if parts.username or parts.password or parts.hostname != "redis":
        return url
    netloc = f":{quote(password, safe='')}@{parts.netloc}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


# --- generation (the `keys` service) -----------------------------------------------------


def _fernet_key():
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


GENERATORS = {
    "django-secret-key": (lambda: secrets.token_urlsafe(50), APP_UID),
    "field-encryption-key": (_fernet_key, APP_UID),
    "postgres-password": (lambda: secrets.token_urlsafe(32), APP_UID),
    "redis-password": (lambda: secrets.token_urlsafe(32), APP_UID),
}


def _write(name, content, uid, mode=0o400):
    _write_at(path(name), content, uid, mode)


def _write_at(target, content, uid, mode=0o400):
    tmp = target.with_name(f".{target.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(content + "\n")
    if os.geteuid() == 0:
        os.chown(tmp, uid, uid)
    os.chmod(tmp, mode)
    os.replace(tmp, target)


def ensure(say=print):
    """Create whichever key files are missing; never replace one. Returns the names made."""
    DIR.mkdir(parents=True, exist_ok=True)
    db_dir = DB_DIR.is_dir()  # a stack from before the second volume has only DIR
    if os.geteuid() == 0:
        # The app writes the setup code here (as 10001); nobody else may look inside.
        os.chown(DIR, APP_UID, APP_UID)
        os.chmod(DIR, 0o711)  # noqa: S103  redis must reach its file; no listing
        if db_dir:
            os.chown(DB_DIR, APP_UID, APP_UID)
            os.chmod(DB_DIR, 0o700)
    made = []
    old = DIR / "postgres-password"
    if db_dir and old.exists():
        # Kept in the shared volume by the first release of this; move it.
        if not read("postgres-password"):
            _write_at(DB_DIR / "postgres-password", old.read_text().strip(), APP_UID)
            say("keys: moved postgres-password to the database keys volume")
        old.unlink()
    for name, (make, uid) in GENERATORS.items():
        if not read(name) and not path(name).exists():
            _write(name, make(), uid)
            made.append(name)
    password = read("redis-password")
    conf = f"requirepass {password}" if password else ""
    if conf and read("redis.conf") != conf:
        _write("redis.conf", conf, REDIS_UID)
        made.append("redis.conf")
    for name in made:
        say(f"keys: generated {name}")
    return made


def replace(name, content):
    """Write a new value for an existing key file (password rotation)."""
    uid = GENERATORS[name][1] if name in GENERATORS else APP_UID
    _write(name, content, uid)
