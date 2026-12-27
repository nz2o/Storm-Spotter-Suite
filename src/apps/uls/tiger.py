"""The local TIGER geocoder (optional component, owner request 2026-12-18).

Installed when COMPOSE_PROFILES includes "tiger" (settings.TIGER_ENABLED): PostGIS's own
TIGER geocoder (the postgis_tiger_geocoder extension, in the Postgres image the stack
already runs), in a database of its own (settings.TIGER_DB_NAME) on the stack's Postgres
server, so the app's database and its backups stay small. A site without it sees nothing.

Loading (Config → FCC ULS Data → Local TIGER geocoder, a background job): the nation tables
(states and counties) once, then each chosen state: its places, county subdivisions, and
every county's faces, edges, street names and address ranges, from the Census Bureau's
TIGER/Line files for the extension's year. PostGIS writes the loader script; its wget,
unzip, psql and shp2pgsql calls are shell functions running apps.uls.tiger_shim (Python
and GDAL's ogr2ogr), so the image needs no extra tools. A state's downloads are deleted
once it's loaded. Census tract and block tables aren't loaded: geocoding doesn't use them.

Geocoding: geocode(address, 1) per address, kept when its rating (0 best, 100 worst) is at
most MAX_RATING; anything weaker counts as a miss (the next geocoder, else the ZIP centre).
Only addresses in loaded states are asked.
"""

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

KEY = "uls.tiger"  # core_site_setting: {"states": {"TN": {"year": 2025, "at": iso}}, ...}
MAX_RATING = 20
LOOKUP_TIMEOUT_MS = 10000
SKIP_TABLES = ("tract", "tabblock20", "bg", "zcta5_raw")  # not used for geocoding
PLATFORM = "sss"
SHIM = Path(__file__).with_name("tiger_shim.py")


class TigerError(Exception):
    pass


def installed():
    return bool(settings.TIGER_ENABLED)


def _login():
    """The TIGER database is set up and loaded as the database's superuser (its extensions'
    tables belong to it) where this service has that password (worker, admin, tiger-setup);
    elsewhere the app's own login, which may geocode (read) with it (apps.core.dbroles)."""
    from spotter import keyfiles

    db = settings.DATABASES["default"]
    owner = getattr(settings, "DB_OWNER_USER", "") or db["USER"]
    password = keyfiles.postgres_password()
    if db["USER"] != owner and password:
        return owner, password
    return db["USER"], db["PASSWORD"]


def _params(dbname=None):
    db = settings.DATABASES["default"]
    user, password = _login()
    return {
        "host": db["HOST"], "port": db["PORT"], "user": user,
        "password": password, "dbname": dbname or settings.TIGER_DB_NAME,
    }  # fmt: skip


# The geocoder's functions (geocode, the loader's) live in the "tiger" schema. PostGIS 3.6's
# bundled geocoder put that schema on the database's search path; the separate
# postgis_tiger_geocoder package used with PostgreSQL 19 (docker/db) doesn't, so both are
# set here: on every connection to the TIGER database, and on the database itself (prepare)
# for the loader script's own SQL.
SEARCH_PATH = '"$user", public, tiger'


def connect(dbname=None, **kwargs):
    import psycopg

    if dbname is None:
        kwargs.setdefault("options", f"-c search_path={SEARCH_PATH.replace(' ', '')}")
    try:
        return psycopg.connect(connect_timeout=10, **_params(dbname), **kwargs)
    except psycopg.Error as exc:
        raise TigerError(f"Can't reach the TIGER database: {exc}".strip()) from exc


def _declare_section():
    """The loader script's opening: its tools as shell functions running the shim."""
    shim = f'"{sys.executable}" "{SHIM}"'
    return "\n".join([
        'TMPDIR="${staging_fold}/temp/"',
        f'sss() {{ {shim} "$@"; }}',
        'sss_get() { sss get "$@"; }',
        'sss_unzip() { sss unzip "$@"; }',
        'sss_sql() { sss sql "$@"; }',
        'sss_load() { sss load "$@"; }',
        "UNZIPTOOL=sss_unzip",
        "PSQL=sss_sql",
        "SHP2PGSQL=sss_load",
        "mkdir -p ${staging_fold} $TMPDIR",
        "cd ${staging_fold}",
        "",
    ])  # fmt: skip


def prepare():
    """Create the TIGER database if it's missing, with the extensions and the loader's
    settings. Safe to run again (the tiger-setup service runs it on every deploy)."""
    import psycopg
    from psycopg import sql

    name = settings.TIGER_DB_NAME
    with connect("postgres", autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            logger.info("TIGER: created database %s", name)
    try:
        with connect(autocommit=True) as conn:
            for ext in (
                "fuzzystrmatch",
                "postgis",
                "postgis_tiger_geocoder",
                "address_standardizer",
            ):
                conn.execute(
                    sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(ext))
                )
            conn.execute("ALTER EXTENSION postgis_tiger_geocoder UPDATE")
            conn.execute(
                sql.SQL("ALTER DATABASE {} SET search_path = " + SEARCH_PATH).format(
                    sql.Identifier(name)
                )
            )
            conn.execute("CREATE SCHEMA IF NOT EXISTS tiger_data")
            conn.execute("UPDATE tiger.loader_lookuptables SET load = false"
                         " WHERE lookup_name = ANY(%s)", [list(SKIP_TABLES)])  # fmt: skip
            conn.execute("UPDATE tiger.loader_variables SET staging_fold = %s",
                         [settings.TIGER_STAGING])  # fmt: skip
            conn.execute("DELETE FROM tiger.loader_platform WHERE os = %s", [PLATFORM])
            conn.execute(
                """INSERT INTO tiger.loader_platform (os, declare_sect, pgbin, wget,
                       unzip_command, psql, path_sep, loader, environ_set_command,
                       county_process_command)
                   SELECT %s, %s, '', 'sss_get', unzip_command, psql, path_sep, loader,
                       environ_set_command, county_process_command
                   FROM tiger.loader_platform WHERE os = 'sh'""",
                [PLATFORM, _declare_section()],
            )
    except psycopg.Error as exc:
        raise TigerError(f"Setting up the TIGER database failed: {exc}".strip()) from exc


# --- what's loaded --------------------------------------------------------------------------


def _record():
    from apps.core.models import SiteSetting

    row = SiteSetting.read(KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    return {"states": dict(value.get("states") or {}), "nation": value.get("nation")}


def _save_record(value, by=None):
    from apps.core.models import SiteSetting

    SiteSetting.objects.update_or_create(key=KEY, defaults={"value": value, "updated_by": by})


def year():
    """The TIGER year the installed extension loads (it moves on with PostGIS upgrades)."""
    with connect() as conn:
        row = conn.execute("SELECT tiger_year FROM tiger.loader_variables LIMIT 1").fetchone()
    return int(row[0]) if row and str(row[0]).isdigit() else None


def loaded_states():
    """{state: year} for states whose load finished."""
    return {st: info.get("year") for st, info in _record()["states"].items()}


def status():
    """For Config: installed, reachable, the year, what's loaded, the database's size."""
    out = {"installed": installed(), "ok": False, "error": "", "year": None, "states": {},
           "nation": None, "size": None}  # fmt: skip
    if not installed():
        return out
    record = _record()
    out["states"] = {st: info for st, info in sorted(record["states"].items())}
    out["nation"] = record["nation"]
    try:
        with connect() as conn:
            row = conn.execute("SELECT tiger_year FROM tiger.loader_variables LIMIT 1").fetchone()
            out["year"] = int(row[0]) if row else None
            out["size"] = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        out["ok"] = True
    except Exception as exc:  # not set up yet, or the server's down
        out["error"] = str(exc).splitlines()[0][:300]
    return out


# --- loading --------------------------------------------------------------------------------


def _env():
    db = settings.DATABASES["default"]
    user, password = _login()
    env = dict(os.environ)
    env.update({
        "PGHOST": str(db["HOST"]), "PGPORT": str(db["PORT"]), "PGUSER": str(user),
        "PGPASSWORD": str(password), "PGDATABASE": settings.TIGER_DB_NAME,
    })  # fmt: skip
    return env


def _run_script(script, label):
    """Run a generated loader script; raise TigerError with the first errors it reported."""
    os.makedirs(settings.TIGER_STAGING, exist_ok=True)
    done = subprocess.run(
        ["/bin/sh", "-s"], input=script, capture_output=True, text=True, env=_env(),
        cwd=settings.TIGER_STAGING,
    )  # fmt: skip
    errors = [line for line in done.stderr.splitlines() if "TIGER_ERROR" in line]
    if done.returncode != 0 or errors:
        detail = "; ".join(e.split("TIGER_ERROR", 1)[1].strip() for e in errors[:3])
        raise TigerError(f"Loading {label} failed: {detail or done.stderr.strip()[-300:]}")


def _drop_state_tables(conn, state):
    rows = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'tiger_data' AND tablename LIKE %s",
        [state.lower() + "\\_%"],
    ).fetchall()
    from psycopg import sql

    for (table,) in rows:
        conn.execute(sql.SQL("DROP TABLE IF EXISTS tiger_data.{} CASCADE").format(
            sql.Identifier(table)))  # fmt: skip


def _drop(conn, table):
    from psycopg import sql

    conn.execute(sql.SQL("DROP TABLE IF EXISTS tiger_data.{} CASCADE").format(
        sql.Identifier(table)))  # fmt: skip


def _state_counts(conn, state):
    from psycopg import sql

    out = {}
    for table in ("edges", "addr", "featnames"):
        name = sql.Identifier("tiger_data", f"{state.lower()}_{table}")
        try:
            out[table] = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(name)).fetchone()[0]
        except Exception:
            conn.rollback()
            out[table] = 0
    return out


def _clear_staging():
    shutil.rmtree(settings.TIGER_STAGING, ignore_errors=True)


def load(states, by=None, should_stop=None, progress=None, reload=False):
    """Load the nation tables if needed, then each state not loaded for this year (all of
    them again with reload). Stops between states when should_stop() says so. Returns
    {"loaded": [...], "skipped": [...], "stopped": bool}."""
    if not installed():
        raise TigerError("The TIGER component isn't installed (COMPOSE_PROFILES=tiger).")
    prepare()
    current = year()
    record = _record()
    done, skipped = [], []
    with connect(autocommit=True) as conn:
        nation_ok = conn.execute(
            "SELECT to_regclass('tiger_data.county_all') IS NOT NULL"
        ).fetchone()[0]
        if reload or not nation_ok or record.get("nation") != current:
            for table in ("state_all", "county_all", "county_all_lookup"):
                _drop(conn, table)
            script = conn.execute("SELECT loader_generate_nation_script(%s)",
                                  [PLATFORM]).fetchone()[0]  # fmt: skip
            _run_script(script, "the nation tables")
            record["nation"] = current
            _save_record(record, by)
            _clear_staging()
        for state in states:
            if should_stop is not None and should_stop():
                return {"loaded": done, "skipped": skipped, "stopped": True}
            have = record["states"].get(state)
            if have and have.get("year") == current and not reload:
                skipped.append(state)
                continue
            if progress is not None:
                progress({"loading": state, "loaded": list(done)})
            _drop_state_tables(conn, state)
            record["states"].pop(state, None)
            _save_record(record, by)
            script = conn.execute("SELECT loader_generate_script(ARRAY[%s], %s)",
                                  [state, PLATFORM]).fetchone()[0]  # fmt: skip
            try:
                _run_script(script, state)
            finally:
                _clear_staging()
            counts = _state_counts(conn, state)
            if not counts["edges"]:
                raise TigerError(f"Loading {state} finished with no roads: try it again.")
            record["states"][state] = {"year": current, "at": timezone.now().isoformat(),
                                       **counts}  # fmt: skip
            _save_record(record, by)
            done.append(state)
    return {"loaded": done, "skipped": skipped, "stopped": False}


def remove(states, by=None):
    """Drop states' tables (no longer wanted)."""
    record = _record()
    with connect(autocommit=True) as conn:
        for state in states:
            _drop_state_tables(conn, state)
            record["states"].pop(state, None)
    _save_record(record, by)


# --- geocoding ------------------------------------------------------------------------------


def geocode_batch(rows):
    """rows: [(id, street, city, state, zip)] -> ({id: (lat, lon, matched)}, asked ids).
    Only rows in loaded states are asked; a match weaker than MAX_RATING isn't kept.
    Raises TigerError if the database can't be used."""
    import psycopg

    states = set(loaded_states())
    ask = [r for r in rows if r[3] in states]
    found, asked = {}, set()
    if not ask:
        return found, asked
    with connect(autocommit=True) as conn:
        conn.execute(f"SET statement_timeout = {LOOKUP_TIMEOUT_MS}")
        for rid, street, city, state, zip_code in ask:
            text = f"{street}, {city}, {state} {zip_code}".strip()
            try:
                row = conn.execute(
                    "SELECT rating, ST_Y(ST_Transform(geomout, 4326)),"
                    " ST_X(ST_Transform(geomout, 4326)), pprint_addy(addy)"
                    " FROM geocode(%s, 1)",
                    [text],
                ).fetchone()
            except psycopg.errors.QueryCanceled:
                asked.add(rid)  # too slow to answer: a miss
                continue
            except psycopg.OperationalError as exc:
                raise TigerError(f"The TIGER database went away: {exc}".strip()) from exc
            asked.add(rid)
            if row and row[0] is not None and row[0] <= MAX_RATING:
                found[rid] = (row[1], row[2], (row[3] or "")[:250])
    return found, asked


def lookup_one(text):
    """One typed address: (lat, lon) or None (any state loaded; for a correction)."""
    if not installed() or not loaded_states():
        return None
    try:
        with connect(autocommit=True) as conn:
            conn.execute(f"SET statement_timeout = {LOOKUP_TIMEOUT_MS}")
            row = conn.execute(
                "SELECT rating, ST_Y(ST_Transform(geomout, 4326)),"
                " ST_X(ST_Transform(geomout, 4326)) FROM geocode(%s, 1)",
                [text],
            ).fetchone()
    except Exception as exc:
        logger.info("TIGER lookup failed: %s", exc)
        return None
    if row and row[0] is not None and row[0] <= MAX_RATING:
        return row[1], row[2]
    return None
