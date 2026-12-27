"""Database logins made from the setup wizard and `keys rotate` (owner request 2026-12-27).

  * The DBA: a Postgres superuser with a name and password the installer picks ("God mode":
    every database on the server, every table, roles, extensions).
  * sss_readonly: a role with no login of its own that can read every table of the app's
    database (now and future ones), for reporting tools; GRANT it to a login to use it.

Passwords are sent to Postgres already hashed (a SCRAM-SHA-256 verifier made here), so
the password itself is never in a SQL statement, a server log or pg_stat_statements.
"""

import base64
import hashlib
import hmac
import re
import secrets

from django.db import connection
from psycopg import sql

READONLY_ROLE = "sss_readonly"
NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{2,62}$")
RESERVED = {"postgres", "public", READONLY_ROLE}
ITERATIONS = 4096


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


def app_is_superuser():
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        row = cursor.fetchone()
    return bool(row and row[0])


def app_role():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        return cursor.fetchone()[0]


def role_exists(name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name])
        return cursor.fetchone() is not None


def create_dba(name, password):
    """Create (or, if it's already a login this wizard made, update) the DBA superuser."""
    name = (name or "").strip().lower()
    if not NAME_RE.match(name) or name in RESERVED or name.startswith("pg_"):
        raise RoleError(
            "A login name is 3 to 63 lowercase letters, digits or underscores, starting with a "
            "letter, and not postgres or pg_…."
        )
    if name == app_role():
        raise RoleError("That's the app's own database login; pick another name.")
    check_password(password)
    if not app_is_superuser():
        raise RoleError(
            "The app's database login isn't a superuser, so it can't make one. Create the DBA "
            "login with psql as an existing superuser instead."
        )
    verifier = scram_verifier(password)
    verb = "ALTER" if role_exists(name) else "CREATE"
    statement = sql.SQL(
        "{} ROLE {} WITH LOGIN SUPERUSER CREATEDB CREATEROLE REPLICATION BYPASSRLS PASSWORD {}"
    ).format(sql.SQL(verb), sql.Identifier(name), sql.Literal(verifier))
    with connection.cursor() as cursor:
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
    tables created later by the app's migrations."""
    me = sql.Identifier(app_role())
    role = sql.Identifier(READONLY_ROLE)
    with connection.cursor() as cursor:
        if not role_exists(READONLY_ROLE):
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        cursor.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(connection.settings_dict["NAME"]), role
            )
        )
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        cursor.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(role))
        cursor.execute(sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(role))
        cursor.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT ON TABLES TO {}"
            ).format(me, role)
        )
        cursor.execute(
            sql.SQL("COMMENT ON ROLE {} IS {}").format(
                role,
                sql.Literal(
                    "Read-only access to the Storm Spotter Suite tables; GRANT it to a login"
                ),
            )
        )


def set_app_password(password):
    """`keys rotate`: the app's own login gets a new password (hashed here)."""
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(app_role()), sql.Literal(scram_verifier(password))
            )
        )
