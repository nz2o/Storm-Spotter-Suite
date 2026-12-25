#!/bin/sh
# One-time move of a stack's database from PostgreSQL 17 (PostGIS 3.5), from before the move
# to PostgreSQL 18, into the stack's current database (now PostgreSQL 19; docker/db). Safe to
# run on every deploy: it does nothing unless there's PostgreSQL 17 data that hasn't been
# moved yet. (A stack's PostgreSQL 18 data moves to 19 differently: docker/db does it when it
# first starts on it.)
#
#   docker/pg-upgrade.sh -p <project> -f docker-compose.deploy.yml   (the deploy job does this)
#   docker/pg-upgrade.sh -f docker-compose.yml                       (local development)
#   OLD_VOLUME=aprsdata docker/pg-upgrade.sh -p aprs-monitor -f docker-compose.aprs.yml
#
# Arguments are passed to `docker compose` as they are.
#
# Why dump and restore, not pg_upgrade: PostgreSQL 18 and later images keep data in a versioned
# folder under /var/lib/postgresql (not /var/lib/postgresql/data), in another volume, and
# pg_upgrade needs both versions' binaries and PostGIS libraries in one container. A dump with
# the new version's own pg_dump is the supported way between major versions and rebuilds
# every index fresh.
#
# What it does:
#   1. Stops the stack.
#   2. Starts the old data under PostgreSQL 17 (service db-old, profile pg-upgrade) and the
#      new, empty server (service db, volume pgsql).
#   3. Copies every database (the app's, and the APRS monitor's if there is one) with
#      the new server's pg_dump and pg_restore, stopping at the first error. Data in UNLOGGED
#      tables (the APRS monitor's positions and counters) isn't copied: it's rebuilt by
#      listening, and Postgres empties those tables after a crash anyway.
#   4. Compares row counts table by table, analyzes, and marks the new volume as done.
#
# The old volume is never changed or removed: to go back, deploy the previous release. Once
# the new database has been checked, remove it by hand (the script prints the command).
# If anything fails, the new volume is removed again, so the next run starts clean, and the
# script exits non-zero so the deploy stops before starting the app on an empty database.
set -eu

OLD_VOLUME="${OLD_VOLUME:-pgdata}"
NEW_VOLUME="pgsql"
MARKER="/var/lib/postgresql/.upgraded-from-17"

c() { docker compose "$@"; }

# Compose project name: from -p, then COMPOSE_PROJECT_NAME, then compose's own default.
project=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ] || [ "$prev" = "--project-name" ]; then project="$arg"; fi
  case "$arg" in --project-name=*) project="${arg#*=}" ;; esac
  prev="$arg"
done
if [ -z "$project" ]; then project="${COMPOSE_PROJECT_NAME:-}"; fi
if [ -z "$project" ]; then
  project=$(docker compose "$@" config --format json \
    | sed -n 's/^ *"name": *"\([^"]*\)".*/\1/p' | head -n 1)
fi
[ -n "$project" ] || { echo "pg-upgrade: can't tell the compose project name" >&2; exit 1; }

old="${project}_${OLD_VOLUME}"
new="${project}_${NEW_VOLUME}"
say() { echo "pg-upgrade: $*"; }

if ! docker volume inspect "$old" >/dev/null 2>&1; then
  say "no PostgreSQL 17 volume ($old): nothing to move"
  exit 0
fi
version=$(c "$@" --profile pg-upgrade run --rm --no-deps -T --entrypoint cat db-old \
  /var/lib/postgresql/data/PG_VERSION 2>/dev/null || true)
if [ "$version" != "17" ]; then
  say "$old holds no PostgreSQL 17 data: nothing to move"
  exit 0
fi
if docker volume inspect "$new" >/dev/null 2>&1; then
  if c "$@" run --rm --no-deps -T --entrypoint test db -f "$MARKER" 2>/dev/null; then
    say "already moved from PostgreSQL 17 ($new); $old is the old copy"
    exit 0
  fi
  echo "pg-upgrade: $new already exists but wasn't filled by this script (the new database was" >&2
  echo "probably started before the move). Nothing was changed. If it holds nothing you" >&2
  echo "need, remove it and run this again: docker volume rm $new" >&2
  exit 1
fi

# Called from the trap with the exit status, then the script's own arguments ("$@" in a
# function is the function's).
cleanup() {
  status=$1
  shift
  if [ "$status" -ne 0 ]; then
    echo "pg-upgrade: FAILED; removing the partly filled $new (the old data in $old is untouched)" >&2
    c "$@" rm -sf db >/dev/null 2>&1 || true
    docker volume rm "$new" >/dev/null 2>&1 || true
  fi
  c "$@" --profile pg-upgrade rm -sf db-old >/dev/null 2>&1 || true
  exit "$status"
}
trap 'cleanup "$?" "$@"' EXIT
trap 'exit 1' INT TERM

say "moving $old (PostgreSQL 17) to $new"
# Every profile's services (APRS too): a --profile here replaces COMPOSE_PROFILES from .env.
c "$@" --profile "*" stop
c "$@" --profile pg-upgrade up -d --wait --no-deps db-old db

# The copy runs inside the new server's container, with its own tools.
c "$@" exec -T db sh -s -- "$MARKER" < "$(dirname "$0")/pg-upgrade-copy.sh"

say "done: the database has moved to $new. The PostgreSQL 17 copy is kept in $old;"
say "once you're happy with the new database, remove it with: docker volume rm $old"
