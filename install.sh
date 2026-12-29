#!/bin/sh
# Fresh installs only. Run from the directory that will contain storm-spotter-suite/.
set -eu
channel=${1:-latest}
if [ "$#" -gt 1 ]; then
    echo "Usage: sh install.sh [dev|latest]" >&2
    exit 2
fi
case "$channel" in
    dev|latest) ;;
    *) echo "Usage: sh install.sh [dev|latest]" >&2; exit 2 ;;
esac

docker compose version >/dev/null
project=storm-spotter-suite
label="com.docker.compose.project=$project"
containers=$(docker ps -aq --filter "label=$label")
volumes=$(docker volume ls -q --filter "label=$label")
if [ -n "$containers$volumes" ] || [ -e "$project" ]; then
    echo "Existing $project installation or directory. Follow the upgrade guide." >&2
    exit 1
fi

umask 077
mkdir "$project"
cd "$project"
file=docker-compose.deploy.yml
curl -fsSL "https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/$file" -o "$file"
cat > .env <<EOF
APP_IMAGE=ghcr.io/nz2o/storm-spotter-suite:$channel
DB_IMAGE=ghcr.io/nz2o/storm-spotter-suite/db:$channel
PUBLIC_BIND=127.0.0.1
ADMIN_BIND=127.0.0.1
EOF

# Compose gives exported variables precedence over the new installation's defaults.
unset APP_IMAGE DB_IMAGE PUBLIC_BIND ADMIN_BIND HOST_PORT ADMIN_HOST_PORT COMPOSE_PROFILES
docker compose -p "$project" -f "$file" config --quiet
docker compose -p "$project" -f "$file" pull
docker compose -p "$project" -f "$file" up -d --wait
echo "Open http://127.0.0.1:8001/setup/ on the Docker host."
echo "Read the one-time code locally with:"
echo "cd $project && docker compose -p $project -f $file logs migrate | grep -A1 'FIRST-TIME SETUP'"
