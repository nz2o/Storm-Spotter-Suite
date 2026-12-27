"""Database logins (owner requests 2026-12-27): separate roles, workable by a DBA.

  * POSTGRES_USER ("spotter"): the database's superuser, made by the Postgres image. Used
    only by the steps that need it: migrate's role step, `keys rotate`, the APRS and TIGER
    setup, loading TIGER data, and making a DBA login. Its password is in its own volume
    (spotter.keyfiles), not mounted in the public web service.
  * sss_app: the app's own login. It owns the app's tables (so migrations and new
    partitions work) but isn't a superuser: no other databases, no roles, no server files
    or programs. The migrate service makes it, gives it the tables (ensure_app_role) and
    writes its password to the keys volume; every service then connects with it.
  * The DBA: a Postgres superuser with a name and password the installer picks ("God mode":
    every database on the server, every table, roles, extensions), from the setup wizard.
  * sss_readonly: a role with no login of its own that can read every table of the app's
    database (now and future ones), for reporting tools; GRANT it to a login to use it.

Passwords are sent to Postgres already hashed (a SCRAM-SHA-256 verifier made here), so
the password itself is never in a SQL statement, a server log or pg_stat_statements.
"""

import base64
import contextlib
import hashlib
import hmac
import logging
import re
import secrets

from django.conf import settings
from django.db import connection
from psycopg import sql

from spotter import keyfiles

logger = logging.getLogger(__name__)

READONLY_ROLE = "sss_readonly"
APP_ROLE = keyfiles.APP_ROLE
NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{2,62}$")
RESERVED = {"postgres", "public", READONLY_ROLE, APP_ROLE}
ITERATIONS = 4096
# What the app's login may own: tables, partitioned tables, views, materialized views,
# sequences (not the ones a table column owns: those follow their table) and foreign tables.
RELKINDS = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW",
            "S": "SEQUENCE", "f": "FOREIGN TABLE"}  # fmt: skip
DEFAULTS = "ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public "
APP_ROLE_OPTIONS = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"


class RoleError(Exception):
    pass


def scram_verifier(password, salt=None, iterations=ITERATIONS):
    """The SCRAM-SHA-256 verifier Postgres stores for a password (RFC 5802/7677)."""
    salt = salt or secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()

    def b64(data):
        return base64.b64encode(data).decode()

    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def check_password(password):
    if len(password) < 16:
        raise RoleError("Use at least 16 characters for a database password.")
    if not password.isascii() or not password.isprintable() or " " in password:
        raise RoleError("Use only plain letters, digits and symbols (no accents or spaces).")


def new_password():
    return secrets.token_urlsafe(24)


# --- the superuser's connection ----------------------------------------------------------


def owner_user():
    return getattr(settings, "DB_OWNER_USER", "") or settings.DATABASES["default"]["USER"]


@contextlib.contextmanager
def owner_cursor(dbname=None):
    """A cursor as the database's superuser (POSTGRES_USER): Django's own connection when
    this process already uses that login, else a separate one with the password from the
    database keys volume. RoleError when this service can't log in as it."""
    db = settings.DATABASES["default"]
    dbname = dbname or db["NAME"]
    if db["USER"] == owner_user() and dbname == db["NAME"]:
        with connection.cursor() as cursor:
            yield cursor
        return
    password = keyfiles.postgres_password()
    if not password:
        raise RoleError(
            "This service can't log in as the database's superuser (its password isn't "
            "mounted here)."
        )
    import psycopg

    try:
        conn = psycopg.connect(
            host=db["HOST"], port=db["PORT"], user=owner_user(), password=password,
            dbname=dbname, autocommit=True, connect_timeout=10,
        )  # fmt: skip
    except psycopg.Error as exc:
        raise RoleError(f"Couldn't log in as the database's superuser: {exc}".strip()) from exc
    with conn, conn.cursor() as cursor:
        yield cursor


def _is_superuser(cursor):
    cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
    row = cursor.fetchone()
    return bool(row and row[0])


def can_make_roles():
    """Can this service make database logins (the DBA)? It needs the superuser."""
    try:
        with owner_cursor() as cursor:
            return _is_superuser(cursor)
    except Exception:  # noqa: BLE001
        return False


def app_role():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        return cursor.fetchone()[0]


def _role_exists(cursor, name):
    cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name])
    return cursor.fetchone() is not None


def role_exists(name):
    with connection.cursor() as cursor:
        return _role_exists(cursor, name)


# --- the DBA and the read-only role (setup wizard) ---------------------------------------


def create_dba(name, password):
    """Create (or, if it's already a login this wizard made, update) the DBA superuser."""
    name = (name or "").strip().lower()
    if (
        not NAME_RE.match(name)
        or name in RESERVED
        or name.startswith("pg_")
        or name == owner_user()
    ):
        raise RoleError(
            "A login name is 3 to 63 lowercase letters, digits or underscores, starting with a "
            "letter, and not postgres, pg_… or one of the app's own logins."
        )
    if name == app_role():
        raise RoleError("That's the app's own database login; pick another name.")
    check_password(password)
    with owner_cursor() as cursor:
        if not _is_superuser(cursor):
            raise RoleError(
                "The database's own login isn't a superuser, so it can't make one. Create the "
                "DBA login with psql as an existing superuser instead."
            )
        verb = "ALTER" if _role_exists(cursor, name) else "CREATE"
        statement = sql.SQL(
            "{} ROLE {} WITH LOGIN SUPERUSER CREATEDB CREATEROLE REPLICATION BYPASSRLS PASSWORD {}"
        ).format(sql.SQL(verb), sql.Identifier(name), sql.Literal(scram_verifier(password)))
        cursor.execute(statement)
        cursor.execute(
            sql.SQL("COMMENT ON ROLE {} IS {}").format(
                sql.Identifier(name),
                sql.Literal("DBA login made by the Storm Spotter Suite setup wizard"),
            )
        )
    return name


def ensure_readonly_role():
    """sss_readonly: SELECT on every table and sequence in the app's schema, including
    tables created later by the app's migrations (whichever of the app's logins makes them)."""
    role = sql.Identifier(READONLY_ROLE)
    with owner_cursor() as cursor:
        if not _role_exists(cursor, READONLY_ROLE):
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        cursor.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(settings.DATABASES["default"]["NAME"]), role
            )
        )
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        cursor.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(role))
        cursor.execute(sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(role))
        for creator in dict.fromkeys([owner_user(), APP_ROLE, app_role()]):
            if not _role_exists(cursor, creator):
                continue
            cursor.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                    "GRANT SELECT ON TABLES TO {}"
                ).format(sql.Identifier(creator), role)
            )
        cursor.execute(
            sql.SQL("COMMENT ON ROLE {} IS {}").format(
                role,
                sql.Literal(
                    "Read-only access to the Storm Spotter Suite tables; GRANT it to a login"
                ),
            )
        )


# --- the app's own login (migrate) --------------------------------------------------------


def ensure_app_role(say=print):
    """The migrate service, as the superuser: make the app's own login (sss_app) if it's
    missing, give it the app's tables, and save its password where the other services read
    it. Returns True when the app's login is ready. Safe to run on every deploy: after the
    first, only what's new changes hands."""
    if not keyfiles.separate_app_login():
        say("db roles: DB_APP_LOGIN is off; every service uses the database's superuser.")
        return False
    with owner_cursor() as cursor:
        if not _is_superuser(cursor):
            say(f"db roles: {owner_user()} isn't a superuser; the app keeps using it.")
            return False
        password = keyfiles.app_db_password()
        new = not password
        if new:
            password = new_password()
            try:
                keyfiles.replace("app-db-password", password)
            except OSError:
                say("db roles: no keys volume to keep the app's password in; the app keeps "
                    "using the database's superuser.")  # fmt: skip
                return False
        # The extensions the app's migrations ask for (only a superuser can create them).
        for ext in ("postgis", "pg_stat_statements"):
            cursor.execute(sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(ext)))
        verb = "ALTER" if _role_exists(cursor, APP_ROLE) else "CREATE"
        cursor.execute(
            sql.SQL("{} ROLE {} WITH " + APP_ROLE_OPTIONS + " PASSWORD {}").format(
                sql.SQL(verb), sql.Identifier(APP_ROLE), sql.Literal(scram_verifier(password))
            )
        )
        if verb == "CREATE":
            cursor.execute(
                sql.SQL("COMMENT ON ROLE {} IS {}").format(
                    sql.Identifier(APP_ROLE),
                    sql.Literal(
                        "The Storm Spotter Suite app's own login: owns its tables, not a superuser"
                    ),  # fmt: skip
                )
            )
            say(f"db roles: made the app's own login, {APP_ROLE}.")
    moved = adopt(settings.DATABASES["default"]["NAME"])
    if moved:
        say(f"db roles: {APP_ROLE} now owns {moved} more of the app's tables and functions.")
    for name in _other_databases():
        n = adopt(name)
        if n:
            say(f"db roles: {APP_ROLE} now owns {n} more tables in {name}.")
    grant_tiger_read()
    return True


def set_role_password(role, password):
    """`keys rotate`: a login gets a new password (hashed here)."""
    with owner_cursor() as cursor:
        cursor.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(scram_verifier(password))
            )
        )


def _database_exists(cursor, name):
    cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name])
    return cursor.fetchone() is not None


def _other_databases():
    """The APRS monitor's database, when it's on this server under the stack's logins."""
    import os

    name = os.environ.get("APRS_DB_NAME") or "aprs"
    if os.environ.get("APRS_DB_USER") or os.environ.get("APRS_DB_HOST"):
        return []
    with owner_cursor() as cursor:
        return [name] if _database_exists(cursor, name) else []


def adopt(dbname):
    """Give the app's login what the superuser owns in a database's public schema (not the
    extensions' own objects), and the rights to make more. Each change is its own short
    transaction with a lock timeout, so a busy table is left for the next run. Returns how
    many objects changed hands."""
    owner, app = sql.Identifier(owner_user()), sql.Identifier(APP_ROLE)
    moved = 0
    with owner_cursor(dbname) as cursor:
        if not _role_exists(cursor, APP_ROLE):
            return 0
        cursor.execute("SET lock_timeout = '10s'")
        for statement in (
            "GRANT CONNECT, TEMPORARY ON DATABASE {db} TO {app}",
            "GRANT USAGE, CREATE ON SCHEMA public TO {app}",
            # Whatever the superuser makes later (an older image's migrations, the APRS
            # setup) is usable by the app straight away; the next run hands it over.
            DEFAULTS + "GRANT ALL ON TABLES TO {app}",
            DEFAULTS + "GRANT ALL ON SEQUENCES TO {app}",
        ):  # fmt: skip
            cursor.execute(
                sql.SQL(statement).format(db=sql.Identifier(dbname), owner=owner, app=app)
            )
        cursor.execute(
            """SELECT c.relname, c.relkind FROM pg_class c
               JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'public' AND c.relowner = %s::regrole
                 AND c.relkind = ANY(%s)
                 AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                                 AND d.objid = c.oid AND (d.deptype = 'e'
                                     OR (c.relkind = 'S' AND d.deptype IN ('a', 'i'))))
               ORDER BY c.relkind = 'S', c.relname""",
            [owner_user(), list(RELKINDS)],
        )
        relations = cursor.fetchall()
        cursor.execute(
            """SELECT p.oid::regprocedure::text FROM pg_proc p
               JOIN pg_namespace n ON n.oid = p.pronamespace
               WHERE n.nspname = 'public' AND p.proowner = %s::regrole
                 AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                                 AND d.objid = p.oid AND d.deptype = 'e')""",
            [owner_user()],
        )
        routines = [r[0] for r in cursor.fetchall()]
        for name, kind in relations:
            stmt = sql.SQL("ALTER {} public.{} OWNER TO {}").format(
                sql.SQL(RELKINDS[kind]), sql.Identifier(name), app
            )
            moved += _try(cursor, stmt, name)
        for signature in routines:
            stmt = sql.SQL("ALTER ROUTINE {} OWNER TO {}").format(sql.SQL(signature), app)
            moved += _try(cursor, stmt, signature)
    return moved


def _try(cursor, statement, label):
    import psycopg

    try:
        cursor.execute(statement)
        return 1
    except Exception as exc:  # noqa: BLE001  psycopg's, or Django's wrapping it
        cause = exc if isinstance(exc, psycopg.Error) else exc.__cause__
        if isinstance(cause, psycopg.errors.LockNotAvailable):
            logger.warning("db roles: %s is busy; it changes hands at the next deploy", label)
        elif isinstance(cause, psycopg.Error):
            logger.warning("db roles: couldn't hand over %s: %s", label, exc)
        else:
            raise
    return 0


def grant_tiger_read():
    """The local TIGER geocoder's database, if there is one: the app's login may geocode
    with it (read). Loading data stays with the superuser."""
    name = getattr(settings, "TIGER_DB_NAME", "") or "tiger"
    with owner_cursor() as cursor:
        if not _database_exists(cursor, name):
            return
    app = sql.Identifier(APP_ROLE)
    with owner_cursor(name) as cursor:
        cursor.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), app)
        )
        for schema in ("public", "tiger", "tiger_data"):
            cursor.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", [schema])
            if not cursor.fetchone():
                continue
            s = sql.Identifier(schema)
            for statement in (
                "GRANT USAGE ON SCHEMA {s} TO {app}",
                "GRANT SELECT ON ALL TABLES IN SCHEMA {s} TO {app}",
                "ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {s} "
                "GRANT SELECT ON TABLES TO {app}",
            ):  # fmt: skip
                cursor.execute(
                    sql.SQL(statement).format(s=s, app=app, owner=sql.Identifier(owner_user()))
                )
