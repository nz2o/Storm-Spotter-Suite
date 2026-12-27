#!/bin/bash
# The database container's entrypoint: moves a stack's PostgreSQL 18 data to PostgreSQL 19
# the first time this image starts on it, then hands over to the image's own entrypoint.
#
# PostgreSQL 18+ images keep their data in a folder named for the version under
# /var/lib/postgresql (18/docker, 19/docker), so this image on an 18 stack's volume would
# otherwise start a new, empty database beside the old one, and the app would migrate into
# that. Whoever starts it (the CI deploy, Dockhand, a plain `docker compose up`), this runs
# first:
#   - 19 data already there, or no 18 data (a new stack): start as usual.
#   - 18 data and no 19 data: pg_upgrade it (both versions' programs are in this image),
#     update the PostGIS, address standardizer and TIGER geocoder extensions, then start.
#
# PG_UPGRADE_MODE (env file): copy (default; the 18 folder is kept as it was, so going back
# is deploying the previous release; needs room for a second copy), clone (copy-on-write
# where the filesystem supports it), or link (hard links: no extra room, minutes not hours,
# but the 18 folder can't be used again once 19 has started). PG_AUTO_UPGRADE=false: don't
# move it; refuse to start instead, so it can be done by hand.
#
# If the move fails, the partly built 19 folder is removed, the 18 data is untouched, and a
# note (.pg-upgrade-failed, with the reason) stops later starts from trying again until it's
# deleted. The database stays down, so the app never starts on an empty one.
set -Eeuo pipefail

OLD_MAJOR=18
NEW_MAJOR="${PG_MAJOR:-19}"
ROOT=/var/lib/postgresql
OLD="$ROOT/$OLD_MAJOR/docker"
NEW="${PGDATA:-$ROOT/$NEW_MAJOR/docker}"
OLD_BIN="/usr/lib/postgresql/$OLD_MAJOR/bin"
NEW_BIN="/usr/lib/postgresql/$NEW_MAJOR/bin"
FAILED="$ROOT/.pg-upgrade-failed"
DONE="$ROOT/.upgraded-$OLD_MAJOR-to-$NEW_MAJOR"
WORK=/tmp/sss-pg-upgrade

say() { echo "sss-db: $*"; }
as_pg() { gosu postgres "$@"; }

needs_upgrade() {
  [ "$(id -u)" = 0 ] || return 1  # a custom user: leave it to the image's entrypoint
  [ ! -s "$NEW/PG_VERSION" ] || return 1
  [ -s "$OLD/PG_VERSION" ] && [ "$(cat "$OLD/PG_VERSION")" = "$OLD_MAJOR" ]
}

server() {  # server <bin dir> <data dir> start|stop: local socket only, no TCP
  as_pg "$1/pg_ctl" -D "$2" -w -t 3600 -l "$WORK/$(basename "$(dirname "$2")").log" "$3" \
    -o "-c listen_addresses='' -c unix_socket_directories=$WORK" >/dev/null
}

sql() {  # sql <bin dir> <user> <db> <query>
  as_pg "$1/psql" -h "$WORK" -U "$2" -d "$3" -X -At -v ON_ERROR_STOP=1 -c "$4"
}

fail() {
  local status=$?
  exec >&2  # the trap runs with the failed command's redirection still in place
  set +e
  say "MOVE TO POSTGRESQL $NEW_MAJOR FAILED (status $status); the $OLD_MAJOR data in $OLD is untouched."
  for log in "$WORK"/*.log "$NEW"/pg_upgrade_output.d/*/*.txt "$NEW"/pg_upgrade_output.d/*/log/*.log; do
    [ -f "$log" ] && { echo "--- $log"; tail -n 40 "$log"; }
  done
  as_pg "$OLD_BIN/pg_ctl" -D "$OLD" -m fast stop >/dev/null 2>&1
  as_pg "$NEW_BIN/pg_ctl" -D "$NEW" -m fast stop >/dev/null 2>&1
  rm -rf "$NEW"
  {
    echo "The move from PostgreSQL $OLD_MAJOR to $NEW_MAJOR failed on $(date -u '+%Y-%m-%d %H:%M UTC')."
    echo "See the database container's log. The $OLD_MAJOR data was not changed."
    echo "Delete this file to try again."
  } > "$FAILED"
  exit 1
}

upgrade() {
  if [ -e "$FAILED" ]; then
    say "an earlier move to PostgreSQL $NEW_MAJOR failed:"
    cat "$FAILED"
    exit 1
  fi
  case "${PG_AUTO_UPGRADE:-true}" in
    off | false | 0 | no)
      say "PostgreSQL $OLD_MAJOR data in $OLD and PG_AUTO_UPGRADE=false: not starting (move it, or set PG_AUTO_UPGRADE=true)."
      exit 1 ;;
  esac
  local mode="${PG_UPGRADE_MODE:-copy}"
  case "$mode" in copy | clone | link) ;; *) say "PG_UPGRADE_MODE must be copy, clone or link"; exit 1 ;; esac
  trap fail ERR

  say "moving the PostgreSQL $OLD_MAJOR data in $OLD to PostgreSQL $NEW_MAJOR ($mode)"
  rm -rf "$WORK" && mkdir -p "$WORK" && chown postgres:postgres "$WORK"
  chown -R postgres:postgres "$OLD"

  # The old server's settings, so the new cluster matches (pg_upgrade requires it).
  server "$OLD_BIN" "$OLD" start
  local su enc provider collate ctype locale
  su=$(as_pg "$OLD_BIN/psql" -h "$WORK" -d postgres -X -At -U "${POSTGRES_USER:-postgres}" \
    -c "SELECT rolname FROM pg_roles WHERE oid = 10")
  IFS='|' read -r enc provider collate ctype locale < <(sql "$OLD_BIN" "$su" template1 \
    "SELECT pg_encoding_to_char(encoding), datlocprovider, datcollate, datctype,
            coalesce(datlocale, '') FROM pg_database WHERE datname = 'template1'")
  server "$OLD_BIN" "$OLD" stop
  local checksums
  checksums=$(as_pg "$OLD_BIN/pg_controldata" "$OLD" | sed -n 's/^Data page checksum version: *//p')

  local args=(-D "$NEW" -U "$su" -E "$enc" --lc-collate="$collate" --lc-ctype="$ctype")
  case "$provider" in
    i) args+=(--locale-provider=icu --icu-locale="$locale") ;;
    b) args+=(--locale-provider=builtin --builtin-locale="$locale") ;;
    *) args+=(--locale-provider=libc) ;;
  esac
  if [ "$checksums" = 0 ]; then args+=(--no-data-checksums); else args+=(--data-checksums); fi
  mkdir -p "$NEW" && chown -R postgres:postgres "$(dirname "$NEW")" && chmod 700 "$NEW"
  as_pg "$NEW_BIN/initdb" "${args[@]}" >"$WORK/initdb.log"

  cd "$WORK"
  as_pg "$NEW_BIN/pg_upgrade" -b "$OLD_BIN" -B "$NEW_BIN" -d "$OLD" -D "$NEW" -U "$su" \
    --socketdir="$WORK" --check >"$WORK/check.log"
  as_pg "$NEW_BIN/pg_upgrade" -b "$OLD_BIN" -B "$NEW_BIN" -d "$OLD" -D "$NEW" -U "$su" \
    --socketdir="$WORK" "--$mode" >"$WORK/upgrade.log"

  # Who may connect, and settings made with ALTER SYSTEM, as they were.
  cp "$OLD/pg_hba.conf" "$NEW/pg_hba.conf"
  [ -f "$OLD/postgresql.auto.conf" ] && cp "$OLD/postgresql.auto.conf" "$NEW/postgresql.auto.conf"
  chown postgres:postgres "$NEW"/*.conf

  # The extensions' new versions, in every database that has them.
  server "$NEW_BIN" "$NEW" start
  local db
  for db in $(sql "$NEW_BIN" "$su" postgres \
      "SELECT datname FROM pg_database WHERE datallowconn ORDER BY 1"); do
    # Every extension behind the version this image has, PostGIS first (the others depend on
    # it). Not postgis_extensions_upgrade(): it would take the geocoder to PostGIS's own
    # version number, which the geocoder no longer has now it's released separately.
    # Some (address_standardizer) ship only an "ANY to latest" script, written to run over
    # any earlier install; for those, mark the installed version ANY and update in one go.
    local ext from
    while IFS='|' read -r ext from; do
      [ -n "$ext" ] || continue
      local stmt="ALTER EXTENSION \"$ext\" UPDATE"
      [ "$from" = ANY ] && stmt="UPDATE pg_extension SET extversion = 'ANY' WHERE extname = '$ext'; $stmt"
      sql "$NEW_BIN" "$su" "$db" "$stmt" >/dev/null
    done < <(sql "$NEW_BIN" "$su" "$db" "
      SELECT e.extname, CASE WHEN EXISTS (
               SELECT FROM pg_extension_update_paths(e.extname) p
                WHERE p.source = e.extversion AND p.target = a.default_version AND p.path IS NOT NULL)
             THEN 'direct' ELSE 'ANY' END
        FROM pg_extension e JOIN pg_available_extensions a ON a.name = e.extname
       WHERE a.default_version IS DISTINCT FROM e.extversion
       ORDER BY e.extname <> 'postgis', e.extname")
    say "$db: $(sql "$NEW_BIN" "$su" "$db" "SELECT coalesce(string_agg(extname || ' ' || extversion, ', ' ORDER BY extname), 'no extensions') FROM pg_extension WHERE extname <> 'plpgsql'")"
  done
  # pg_upgrade carries the planner statistics over; fill in any it couldn't.
  as_pg "$NEW_BIN/vacuumdb" -h "$WORK" -U "$su" --all --analyze-in-stages --missing-stats-only --quiet
  server "$NEW_BIN" "$NEW" stop

  trap - ERR
  date -u '+%Y-%m-%d %H:%M UTC' > "$DONE"
  rm -rf "$WORK"
  say "done: the database is on PostgreSQL $NEW_MAJOR."
  if [ "$mode" = link ]; then
    say "the $OLD_MAJOR folder ($OLD) shares files with the new one and can't be used again; remove it once you're happy."
  else
    say "the $OLD_MAJOR copy is kept in $OLD; once you're happy with the new database, remove it from the volume."
  fi
}

# The database login: the env file's POSTGRES_PASSWORD, else the one the stack's `keys`
# service generated (spotter/keyfiles.py). Postgres sets it on an empty data folder only;
# an existing database keeps its password (`keys rotate` changes it).
# The database keys volume (SSS_DBKEYS_DIR); the shared keys volume on stacks from before it.
for dir in "${SSS_DBKEYS_DIR:-/run/sss-dbkeys}" "${SSS_KEYS_DIR:-/run/sss-keys}"; do
  if [ -z "${POSTGRES_PASSWORD:-}" ] && [ -z "${POSTGRES_PASSWORD_FILE:-}" ] \
    && [ -r "$dir/postgres-password" ]; then
    export POSTGRES_PASSWORD_FILE="$dir/postgres-password"
  fi
done
# Only password logins (SCRAM), over the network included; never trust.
export POSTGRES_HOST_AUTH_METHOD="${POSTGRES_HOST_AUTH_METHOD:-scram-sha-256}"

if needs_upgrade; then
  upgrade
fi
exec docker-entrypoint.sh "$@"
