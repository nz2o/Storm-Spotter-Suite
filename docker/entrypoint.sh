#!/bin/sh
# One image, several roles. The compose service picks the role via `command:`.
# Gunicorn runs with --no-control-socket: nothing here uses its control interface, and its
# default socket directory (/app/.gunicorn) isn't writable by the app user.
set -eu

role="${1:-web}"

# Before starting, apply any migrations this image has that the database doesn't (a
# container upgraded on its own by Dockhand or Watchtower, without the `migrate` service).
# A Postgres lock keeps it to one container at a time; when nothing is pending it only
# checks. AUTO_MIGRATE=false in the env file leaves it to the `migrate` service alone.
auto_migrate() {
  case "${AUTO_MIGRATE:-true}" in
    false | 0 | no | off) ;;
    *) python manage.py "$@" ;;
  esac
}

# Names this service in Config → Status → Errors & warnings.
export SSS_SERVICE="$role"

# Services that never need the database's superuser forget its password (from the env file)
# once the app's own login is set up (apps.core.dbroles), so code running in them can't
# read it. admin, worker and migrate keep it (DBA logins, TIGER loads, roles).
case "$role" in
  web | beat | nwws | aprs-api | aprs-listen)
    case "${DB_APP_LOGIN:-true}" in
      false | 0 | no | off) ;;
      *)
        if [ -s "${SSS_KEYS_DIR:-/run/sss-keys}/app-db-password" ]; then
          unset POSTGRES_PASSWORD POSTGRES_PASSWORD_FILE
        fi
        ;;
    esac
    ;;
esac

case "$role" in
  keys)
    # Runs as root, before anything else (docker-compose.deploy.yml): creates the stack's
    # generated keys and passwords once (spotter/keyfiles.py). `keys rotate` makes new
    # database and Redis passwords (`keys rotate --help`).
    shift
    if [ "${1:-}" = "rotate" ]; then
      shift
      export SSS_DB_LOGIN=owner  # the database's superuser: it changes logins' passwords
      exec python manage.py rotate_passwords "$@"
    fi
    exec python -c "from spotter import keyfiles; keyfiles.ensure()"
    ;;
  web | admin)
    auto_migrate migrate_if_needed
    # `admin` is the same app under the admin settings/URLconf (FR-111).
    if [ "$role" = "admin" ]; then
      export DJANGO_SETTINGS_MODULE=spotter.settings.admin
      # While first-time setup is open, repeat its one-time code in this service's log.
      python manage.py setup_prepare --show || true
    fi
    exec gunicorn spotter.wsgi:application \
      --config python:spotter.gunicorn_conf \
      --bind 0.0.0.0:8000 \
      --workers "${WEB_CONCURRENCY:-3}" \
      --access-logfile - \
      --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}" \
      --no-control-socket
    ;;
  worker)
    auto_migrate migrate_if_needed
    # CELERY_CONCURRENCY: worker processes (about 75 MB each); unset, one per CPU.
    exec celery -A spotter worker --loglevel "${LOG_LEVEL:-INFO}" \
      --queues "${CELERY_QUEUES:-default,ingest,relay}" \
      ${CELERY_CONCURRENCY:+--concurrency "$CELERY_CONCURRENCY"}
    ;;
  beat)
    auto_migrate migrate_if_needed
    exec celery -A spotter beat --loglevel "${LOG_LEVEL:-INFO}" \
      --schedule /tmp/celerybeat-schedule
    ;;
  nwws)
    # NWWS-OI listener: idles until switched on in Config → NWWS-OI.
    auto_migrate migrate_if_needed
    exec python manage.py nwws_listen
    ;;
  aprs-migrate)
    # APRS monitor (FR-167/168): its own database (APRS_DB_NAME, default "aprs"), created
    # here if missing, with PostGIS; then its migrations and hourly partitions.
    export DJANGO_SETTINGS_MODULE=spotter.settings.aprs
    # As the database's superuser (it may create the database), then the tables go to the
    # app's own login.
    export SSS_DB_LOGIN=owner
    exec python manage.py aprs_prepare
    ;;
  aprs-api)
    export DJANGO_SETTINGS_MODULE=spotter.settings.aprs
    auto_migrate aprs_prepare --if-needed
    exec gunicorn spotter.wsgi:application \
      --bind 0.0.0.0:8000 \
      --workers "${APRS_API_WORKERS:-2}" \
      --access-logfile - \
      --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}" \
      --no-control-socket
    ;;
  aprs-listen)
    # Receive-only APRS-IS listener: waits until a site sends its area.
    export DJANGO_SETTINGS_MODULE=spotter.settings.aprs
    auto_migrate aprs_prepare --if-needed
    exec python manage.py aprs_listen
    ;;
  tiger-setup)
    # Local TIGER geocoder (optional, COMPOSE_PROFILES=tiger): its own database, created
    # here if missing, with the extensions; the data is loaded from Config → FCC ULS Data.
    export SSS_DB_LOGIN=owner  # creates the database and its extensions
    exec python manage.py tiger_prepare
    ;;
  migrate)
    # The app's own database login (sss_app, not a superuser), as the superuser: made if
    # missing and given the app's tables (apps.core.dbroles). Everything after uses it.
    SSS_DB_LOGIN=owner python manage.py db_roles \
      || echo "db_roles failed; the app keeps its current database login" >&2
    # Migrations, partitions and policy documents (FR-103), under the same lock as above.
    python manage.py migrate_if_needed --always
    # Dev only: select DEV_SEED_CWA as primary if no office is selected yet (no-op if unset).
    python manage.py seed_dev_cwa || echo "seed_dev_cwa failed; continuing" >&2
    # Creates the first superuser from DJANGO_SUPERUSER_* only if none exists yet.
    python manage.py bootstrap_admin
    # A new install (no administrator yet): the one-time code for first-time setup.
    exec python manage.py setup_prepare
    ;;
  manage)
    shift
    exec python manage.py "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
