#!/bin/sh
# One image, several roles. The compose service picks the role via `command:`.
# Gunicorn runs with --no-control-socket: nothing here uses its control interface, and its
# default socket directory (/app/.gunicorn) isn't writable by the app user.
set -eu

role="${1:-web}"
# Names this service in Config → Status → Errors & warnings.
export SSS_SERVICE="$role"

case "$role" in
  web | admin)
    # `admin` is the same app under the admin settings/URLconf (FR-111).
    if [ "$role" = "admin" ]; then
      export DJANGO_SETTINGS_MODULE=spotter.settings.admin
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
    exec celery -A spotter worker --loglevel "${LOG_LEVEL:-INFO}" \
      --queues "${CELERY_QUEUES:-default,ingest,relay}"
    ;;
  beat)
    exec celery -A spotter beat --loglevel "${LOG_LEVEL:-INFO}" \
      --schedule /tmp/celerybeat-schedule
    ;;
  nwws)
    # NWWS-OI listener: idles until switched on in Config → NWWS-OI.
    exec python manage.py nwws_listen
    ;;
  aprs-migrate)
    # APRS monitor (FR-167/168): its own database (APRS_DB_NAME, default "aprs"), created
    # here if missing, with PostGIS; then its migrations and hourly partitions.
    export DJANGO_SETTINGS_MODULE=spotter.settings.aprs
    exec python manage.py aprs_prepare
    ;;
  aprs-api)
    export DJANGO_SETTINGS_MODULE=spotter.settings.aprs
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
    exec python manage.py aprs_listen
    ;;
  tiger-setup)
    # Local TIGER geocoder (optional, COMPOSE_PROFILES=tiger): its own database, created
    # here if missing, with the extensions; the data is loaded from Config → FCC ULS Data.
    exec python manage.py tiger_prepare
    ;;
  migrate)
    python manage.py migrate --noinput
    python manage.py ensure_partitions
    # Policy documents users agree to (FR-103): new version when the text changed.
    python manage.py sync_policies
    # Dev only: select DEV_SEED_CWA as primary if no office is selected yet (no-op if unset).
    python manage.py seed_dev_cwa || echo "seed_dev_cwa failed; continuing" >&2
    # Creates the first superuser from DJANGO_SUPERUSER_* only if none exists yet.
    exec python manage.py bootstrap_admin
    ;;
  manage)
    shift
    exec python manage.py "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
