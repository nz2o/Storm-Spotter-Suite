"""Stand-ins for the tools PostGIS's TIGER loader script calls (wget, unzip, psql and
shp2pgsql), so loading needs nothing beyond the app image: Python downloads and unzips,
psycopg runs the SQL, and GDAL's ogr2ogr (already in the image) loads the shapefiles.

Run as a plain script (no Django) by the loader script's shell functions; the database
comes from the PG* environment variables apps.uls.tiger sets.

    python tiger_shim.py get URL [--mirror ...]
    python tiger_shim.py unzip -o -d DIR ZIP
    python tiger_shim.py sql -c "SQL"          (or SQL on stdin; nothing to do if empty)
    python tiger_shim.py load [-D] [-c|-a] -s SRID -g GEOM [-W ENC] FILE TABLE
"""

import os
import subprocess
import sys
import urllib.parse
import zipfile

USER_AGENT = "storm-spotter-suite TIGER loader"
TRIES = 3


def get(args):
    """Download into ./host/path, as wget --mirror does; a file already there is kept (so a
    stopped load resumes without downloading it again). A missing file isn't an error:
    TIGER doesn't publish every table for every county."""
    url = next((a for a in args if a.startswith(("http://", "https://"))), None)
    if url is None:
        return 0
    parts = urllib.parse.urlsplit(url)
    path = os.path.join(parts.netloc, parts.path.lstrip("/"))
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return 0
    import httpx

    os.makedirs(os.path.dirname(path), exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    for attempt in range(1, TRIES + 1):
        try:
            with httpx.stream("GET", url, headers=headers, timeout=300,
                              follow_redirects=True) as r:  # fmt: skip
                if r.status_code == 404:
                    print(f"tiger: not published: {url}", file=sys.stderr)
                    return 0
                r.raise_for_status()
                with open(path + ".part", "wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
        except (httpx.HTTPError, OSError) as exc:
            error = exc
        else:
            os.replace(path + ".part", path)
            return 0
        print(f"tiger: download try {attempt} failed: {url}: {error}", file=sys.stderr)
    print(f"TIGER_ERROR download failed: {url}", file=sys.stderr)
    return 1


def unzip(args):
    """unzip -o -d DIR ZIP; an unmatched shell glob arrives as the pattern itself: nothing."""
    target = args[args.index("-d") + 1]
    archive = args[-1]
    if not os.path.exists(archive):
        return 0
    try:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(target)
    except zipfile.BadZipFile:
        os.remove(archive)  # a broken download: fetched again next time
        print(f"TIGER_ERROR bad zip file (removed): {archive}", file=sys.stderr)
        return 1
    return 0


def sql(args):
    import psycopg

    text = args[args.index("-c") + 1] if "-c" in args else sys.stdin.read()
    if not text.strip():
        return 0  # the end of a "shp2pgsql | psql" pipe: load() did the work
    try:
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(text)
    except psycopg.Error as exc:
        print(f"TIGER_ERROR sql: {exc}".strip(), file=sys.stderr)
        return 1
    return 0


def load_command(args):
    """The ogr2ogr command for a shp2pgsql call, or None if the file isn't there."""
    srid, geom = "4269", "the_geom"
    if "-s" in args:
        srid = args[args.index("-s") + 1]
    if "-g" in args:
        geom = args[args.index("-g") + 1]
    source, table = args[-2], args[-1]
    if not os.path.exists(source):
        return None
    command = [
        "ogr2ogr", "-f", "PostgreSQL", "PG:", source, "-nln", table.lower(),
        "-lco", f"GEOMETRY_NAME={geom}", "-lco", "FID=gid", "-lco", "SPATIAL_INDEX=NONE",
        "-lco", "PRECISION=NO", "-a_srs", f"EPSG:{srid}", "-nlt", "PROMOTE_TO_MULTI",
        "--config", "PG_USE_COPY", "YES",
    ]  # fmt: skip
    command.append("-append" if "-a" in args else "-overwrite")
    return command


def load(args):
    command = load_command(args)
    if command is None:
        return 0
    # ogr2ogr with arguments from PostGIS's own loader script (file and table names).
    done = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
    if done.returncode != 0:
        print(f"TIGER_ERROR load {args[-2]}: {done.stderr.strip()[:500]}", file=sys.stderr)
    return done.returncode


OPS = {"get": get, "unzip": unzip, "sql": sql, "load": load}

if __name__ == "__main__":
    op, *rest = sys.argv[1:]
    sys.exit(OPS[op](rest))
