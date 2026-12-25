#!/bin/sh
# The copying half of docker/pg-upgrade.sh. Runs inside the new database container (fed
# on stdin by `docker compose exec -T db sh -s`), so its pg_dump and pg_restore are the new
# version's. It reads the old server at host db-old. Passwords come from the container's own
# environment and are never printed.
#
# Argument: the marker file to create once everything has been copied and checked.
set -eu

marker="$1"
export PGPASSWORD="$POSTGRES_PASSWORD"
user="$POSTGRES_USER"
old() { psql -h db-old -U "$user" -X -v ON_ERROR_STOP=1 -At "$@"; }
new() { psql -U "$user" -X -v ON_ERROR_STOP=1 -At "$@"; }

# Roles other than the server's own superuser (normally there are none).
pg_dumpall -h db-old -U "$user" --roles-only \
  | grep -v -E "^(CREATE|ALTER) ROLE \"?${user}\"?[ ;]" \
  | new -d postgres -q >/dev/null

# Every logged table, as a query counting its rows: "schema.table count".
cat > /tmp/count.sql <<'SQL'
SELECT format('SELECT %L, count(*) FROM %I.%I;', n.nspname || '.' || c.relname,
              n.nspname, c.relname)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r'
  AND c.relpersistence = 'p'
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
ORDER BY 1;
SQL

dbs=$(old -d postgres -c \
  "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1")
for db in $dbs; do
  echo "pg-upgrade: copying database $db"
  new -d postgres -c "SET client_min_messages = warning" \
    -c "DROP DATABASE IF EXISTS \"$db\"" >/dev/null
  # UNLOGGED tables keep their definitions but not their rows (the APRS monitor's busy
  # tables: rebuilt by listening).
  pg_dump -h db-old -U "$user" -Fc --no-unlogged-table-data "$db" \
    | pg_restore -U "$user" -d postgres --create --exit-on-error
  old -d "$db" -f /tmp/count.sql | old -d "$db" -F " " > /tmp/old-counts
  new -d "$db" -f /tmp/count.sql | new -d "$db" -F " " > /tmp/new-counts
  if ! cmp -s /tmp/old-counts /tmp/new-counts; then
    echo "pg-upgrade: row counts differ in $db (old, then new):" >&2
    diff /tmp/old-counts /tmp/new-counts >&2 || true
    exit 1
  fi
  echo "pg-upgrade: $db: $(wc -l < /tmp/new-counts | tr -d ' ') tables, row counts match"
done

vacuumdb -U "$user" --all --analyze-in-stages --quiet
touch "$marker"
