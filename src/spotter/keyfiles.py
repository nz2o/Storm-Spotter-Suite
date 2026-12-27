"""Generated keys and passwords for a stack (owner request 2026-12-27): nobody has to make
them up or keep them in the env file. No Django imports: the settings modules use it.

The `keys` service (entrypoint role "keys", run as root before anything else) creates each
file below in the stack's private volume (SSS_KEYS_DIR, /run/sss-keys) once, with random
contents, readable only by the service that needs it. Every other service mounts the
volume read-only. A value set in the env file still wins (existing stacks keep theirs).

    django-secret-key    app (10001)  signs sessions and links: DJANGO_SECRET_KEY
    field-encryption-key app          encrypts secrets in the database: FIELD_ENCRYPTION_KEY
    postgres-password    app          the database login (Postgres takes it at first start,
                                      via docker/db/sss-db-entrypoint.sh): POSTGRES_PASSWORD
    redis-password       app          Redis's password, added to REDIS_URL
    redis.conf           redis (999)  `requirepass` for redis-server
    setup-code           app          the first-install wizard's one-time code (written by
                                      the migrate service; see apps.core.setup)
"""

import base64
import os
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

APP_UID = 10001
REDIS_UID = 999
DIR = Path(os.environ.get("SSS_KEYS_DIR", "/run/sss-keys"))


def path(name):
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
    return os.environ.get("POSTGRES_PASSWORD") or read("postgres-password")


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
    target = path(name)
    tmp = target.with_name(f".{name}.tmp")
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
    if os.geteuid() == 0:
        # The app writes the setup code here (as 10001); nobody else may look inside.
        os.chown(DIR, APP_UID, APP_UID)
        os.chmod(DIR, 0o711)  # noqa: S103  db and redis must reach their files; no listing
    made = []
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
