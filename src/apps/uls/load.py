"""Putting an FCC file (amateur or GMRS) into uls_license (FR-24).

The records go into temporary tables with COPY, then one INSERT ... ON CONFLICT updates the
license table:
- a license whose details haven't changed isn't rewritten (no churn, no bloat);
- a license whose address changed loses its location and is queued for geocoding; one whose
  address is the same keeps it, so a weekly reload doesn't geocode anything again;
- the full file also deletes licenses no longer active in it; a daily file deletes the ones
  it says were cancelled, expired or terminated.

A full file with far fewer active licenses than we already hold (under half) is refused as
truncated rather than deleting most of the table.

Callsign checks (owner request 2026-12-21) also need to know about callsigns with no active
license: uls_inactive keeps the latest inactive license header of each such callsign
(cancelled, expired, terminated, pending legal status...). A full file replaces the
service's rows; a daily file updates the callsigns it lists. A callsign with an active
license has no row there.
"""

from django.db import connection, transaction
from django.utils import timezone

from . import fcc
from .normalize import RAW_KEY_SQL, po_box_sql


class LoadError(Exception):
    pass


COLUMNS = [
    "callsign", "name", "first_name", "last_name", "applicant_type", "operator_class",
    "trustee_callsign", "previous_callsign", "street", "po_box", "city", "state", "zip_code",
    "granted", "expires", "last_action",
]  # fmt: skip
TEMP = """
DROP TABLE IF EXISTS pg_temp.uls_t_hd, pg_temp.uls_t_hx, pg_temp.uls_t_en, pg_temp.uls_t_am;
CREATE TEMP TABLE uls_t_hx (usi bigint, callsign text, status text, service text,
    granted date, expires date, last_action date) ON COMMIT DROP;
CREATE TEMP TABLE uls_t_hd (usi bigint, callsign text, status text, service text,
    granted date, expires date, last_action date) ON COMMIT DROP;
CREATE TEMP TABLE uls_t_en (usi bigint, name text, first_name text, last_name text,
    street text, po_box text, city text, state text, zip_code text, applicant_type text)
    ON COMMIT DROP;
CREATE TEMP TABLE uls_t_am (usi bigint, operator_class text, trustee_callsign text,
    previous_callsign text) ON COMMIT DROP;
"""
# Active, and one of this service's FCC radio service codes (parameter "codes").
ACTIVE = "h.status = 'A' AND h.service = ANY(%(codes)s)"
UPSERT = f"""
WITH src AS (
    SELECT h.usi, h.callsign, e.name, e.first_name, e.last_name, e.applicant_type,
        coalesce(a.operator_class, '') AS operator_class,
        coalesce(a.trustee_callsign, '') AS trustee_callsign,
        coalesce(a.previous_callsign, '') AS previous_callsign,
        e.street, e.po_box, e.city, e.state, e.zip_code,
        h.granted, h.expires, h.last_action
    FROM uls_t_hd h
    JOIN (SELECT DISTINCT ON (usi) * FROM uls_t_en ORDER BY usi) e USING (usi)
    LEFT JOIN (SELECT DISTINCT ON (usi) * FROM uls_t_am ORDER BY usi) a USING (usi)
    WHERE {ACTIVE}
), up AS (
    INSERT INTO uls_license AS l (usi, service, {", ".join(COLUMNS)}, raw_key, po_box_address,
        precision, geocode_source, geocode_due, loaded_at)
    SELECT usi, %(service)s, {", ".join(COLUMNS)}, {RAW_KEY_SQL.format(p="src.")},
        {po_box_sql("src.")}, '', '',
        %(now)s, %(now)s
    FROM src
    ON CONFLICT (usi) DO UPDATE SET
        {", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS)},
        service = EXCLUDED.service,
        loaded_at = EXCLUDED.loaded_at,
        raw_key = EXCLUDED.raw_key,
        po_box_address = EXCLUDED.po_box_address,
        norm_key = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.norm_key END,
        location = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.location END,
        area_county = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.area_county END,
        area_zip = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.area_zip END,
        precision = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.precision ELSE '' END,
        geocode_source = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.geocode_source ELSE '' END,
        geocoded_at = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.geocoded_at END,
        geocode_due = CASE WHEN l.raw_key = EXCLUDED.raw_key THEN l.geocode_due
            ELSE EXCLUDED.geocode_due END
    WHERE ({", ".join(f"l.{c}" for c in COLUMNS)}, l.raw_key, l.service)
        IS DISTINCT FROM ({", ".join(f"EXCLUDED.{c}" for c in COLUMNS)}, EXCLUDED.raw_key,
            EXCLUDED.service)
    RETURNING (xmax = 0) AS inserted, l.raw_key
)
SELECT count(*) FILTER (WHERE inserted), count(*) FILTER (WHERE NOT inserted) FROM up
"""  # noqa: S608  (built from this module's constants only)
DELETE_FULL = f"""
DELETE FROM uls_license l WHERE l.service = %(service)s AND NOT EXISTS (
    SELECT 1 FROM uls_t_hd h WHERE h.usi = l.usi AND {ACTIVE})
"""  # noqa: S608
DELETE_DAILY = f"""
DELETE FROM uls_license l USING uls_t_hd h
WHERE h.usi = l.usi AND l.service = %(service)s AND NOT ({ACTIVE})
"""  # noqa: S608
# The latest inactive license per callsign of this service, from a temp table of headers
# ({table}: uls_t_hx in a full load, uls_t_hd in a daily one), unless the callsign has an
# active license.
INACTIVE_UPSERT = """
WITH src AS (
    SELECT DISTINCT ON (h.callsign) h.callsign, h.status, h.usi, h.granted, h.expires,
        h.last_action
    FROM {table} h
    WHERE h.status <> 'A' AND h.status <> '' AND h.callsign <> ''
        AND h.service = ANY(%(codes)s)
    ORDER BY h.callsign, coalesce(h.last_action, h.expires, h.granted) DESC NULLS LAST,
        h.usi DESC
)
INSERT INTO uls_inactive AS i (callsign, service, status, usi, granted, expires,
    last_action, loaded_at)
SELECT callsign, %(service)s, left(status, 1), usi, granted, expires, last_action, %(now)s
FROM src
WHERE NOT EXISTS (SELECT 1 FROM uls_license l WHERE l.callsign = src.callsign)
ON CONFLICT (callsign, service) DO UPDATE SET
    status = EXCLUDED.status, usi = EXCLUDED.usi, granted = EXCLUDED.granted,
    expires = EXCLUDED.expires, last_action = EXCLUDED.last_action,
    loaded_at = EXCLUDED.loaded_at
WHERE (i.status, i.usi, i.granted, i.expires, i.last_action)
    IS DISTINCT FROM (EXCLUDED.status, EXCLUDED.usi, EXCLUDED.granted, EXCLUDED.expires,
        EXCLUDED.last_action)
"""
# Full: rows the file no longer lists as inactive. Both: callsigns that are active again.
INACTIVE_DELETE_FULL = """
DELETE FROM uls_inactive i WHERE i.service = %(service)s AND NOT EXISTS (
    SELECT 1 FROM uls_t_hx h WHERE h.callsign = i.callsign)
"""
INACTIVE_DELETE_ACTIVE = """
DELETE FROM uls_inactive i WHERE i.service = %(service)s
    AND EXISTS (SELECT 1 FROM uls_license l WHERE l.callsign = i.callsign)
    AND i.callsign IN (SELECT callsign FROM {table})
"""
HEADER_COLUMNS = ["usi", "callsign", "status", "service", "granted", "expires", "last_action"]


def _copy(cursor, table, columns, rows):
    n = 0
    with cursor.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)
            n += 1
    return n


ANALYZE_AFTER = 20000  # changed licenses in a daily file that are worth fresh statistics


def load(archive, full, now=None, service="amateur"):
    """Apply one opened ULS zip of one service (amateur or gmrs): a full file replaces that
    service's licenses, a daily file changes them; the other service's are never touched.
    Returns counts: records read, licenses added, updated, removed and held after."""
    from .models import License

    now = now or timezone.now()
    codes = fcc.SERVICES[service]["codes"]
    params = {"now": now, "service": service, "codes": codes}
    held = License.objects.filter(service=service).count()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(TEMP)
        if full:
            # Only active licenses: the full file also lists many expired and cancelled
            # ones, whose names and addresses we'd only throw away.
            active = set()

            def wanted_headers():
                for row in fcc.headers(archive):
                    if row[2] == "A" and row[3] in codes:
                        active.add(row[0])
                        yield row

            hd = _copy(cursor, "uls_t_hd", HEADER_COLUMNS, wanted_headers())
            if held and hd < held / 2:
                raise LoadError(
                    f"The file lists {hd:,} active licenses against {held:,} held now: it "
                    "looks truncated, so nothing was changed."
                )
            # A second pass for the inactive ones (callsign checks): headers only.
            inactive = (r for r in fcc.headers(archive) if r[2] != "A" and r[3] in codes)
            _copy(cursor, "uls_t_hx", HEADER_COLUMNS, inactive)
            cursor.execute("CREATE INDEX ON uls_t_hx (callsign)")
            en = (r for r in fcc.entities(archive) if r[0] in active)
            am = (r for r in fcc.amateurs(archive) if r[0] in active)
        else:
            hd = _copy(cursor, "uls_t_hd", HEADER_COLUMNS, fcc.headers(archive))
            en, am = fcc.entities(archive), fcc.amateurs(archive)
        en_n = _copy(
            cursor,
            "uls_t_en",
            ["usi", "name", "first_name", "last_name", "street", "po_box", "city", "state",
             "zip_code", "applicant_type"],
            en,
        )  # fmt: skip
        _copy(
            cursor,
            "uls_t_am",
            ["usi", "operator_class", "trustee_callsign", "previous_callsign"],
            am,
        )
        cursor.execute("ANALYZE uls_t_hd; ANALYZE uls_t_hx; ANALYZE uls_t_en; ANALYZE uls_t_am")
        cursor.execute(UPSERT, params)
        added, updated = cursor.fetchone()
        cursor.execute(DELETE_FULL if full else DELETE_DAILY, params)
        removed = cursor.rowcount
        headers = "uls_t_hx" if full else "uls_t_hd"
        cursor.execute(INACTIVE_UPSERT.format(table=headers), params)
        if full:
            cursor.execute(INACTIVE_DELETE_FULL, params)
        cursor.execute(INACTIVE_DELETE_ACTIVE.format(table="uls_t_hd"), params)
        # Fresh planner statistics after a reload, rather than waiting for autovacuum to notice:
        # until then the map and geocoding queries plan against the old row counts.
        if full or added + updated + removed > ANALYZE_AFTER:
            cursor.execute("ANALYZE uls_license; ANALYZE uls_inactive")
    return {
        "records": hd,
        "entities": en_n,
        "added": added,
        "updated": updated,
        "removed": removed,
        "active": License.objects.filter(service=service).count(),
    }
