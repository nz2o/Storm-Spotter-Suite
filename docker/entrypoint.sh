#!/bin/sh
# One image, several roles. The compose service picks the role via `command:`.
set -eu

role="${1:-web}"

case "$role" in
  web | admin)
    # `admin` is the same app under the admin settings/URLconf (FR-111).
    if [ "$role" = "admin" ]; then
      export DJANGO_SETTINGS_MODULE=spotter.settings.admin
    fi
    exec gunicorn spotter.wsgi:application \
      --bind 0.0.0.0:8000 \
      --workers "${WEB_CONCURRENCY:-3}" \
      --access-logfile - \
      --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}"
    ;;
  worker)
    exec celery -A spotter worker --loglevel "${LOG_LEVEL:-INFO}"
    ;;
  beat)
    exec celery -A spotter beat --loglevel "${LOG_LEVEL:-INFO}" \
      --schedule /tmp/celerybeat-schedule
    ;;
  migrate)
    python manage.py migrate --noinput
    python manage.py ensure_partitions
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
