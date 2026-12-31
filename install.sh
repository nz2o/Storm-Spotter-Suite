#!/bin/sh
# Fresh installs only. Run from the directory that will contain storm-spotter-suite/.
set -eu
channel=latest
local_only=false
case "${1:-}" in
    dev|latest) channel=$1; shift ;;
esac
profiles=aprs
tiger=false
for option in "$@"; do
    case "$option" in
        --local-only) local_only=true ;;
        --no-aprs) profiles= ;;
        --tiger) tiger=true ;;
        *)
            echo "Usage: sh install.sh [dev|latest] [--local-only] [--no-aprs] [--tiger]" >&2
            exit 2
            ;;
    esac
done
if [ "$tiger" = true ]; then
    profiles=${profiles:+$profiles,}tiger
fi

# Ask the local kernel for the preferred source address. No packet is sent.
# Avoid guessing from hostname -I, which also lists Docker bridge addresses.
lan_address() {
    ip -4 route get 192.0.2.1 2>/dev/null | awk '
        NR == 1 {
            for (i = 1; i < NF; i++) {
                if ($i == "dev" && $(i+1) ~ /^(lo$|docker|br-|veth|tun|wg)/) exit
                if ($i == "src") addr = $(i+1)
            }
            if (split(addr, octet, "[.]") != 4) exit
            for (i = 1; i <= 4; i++)
                if (octet[i] !~ /^[0-9]+$/ || octet[i] > 255) exit
            if (octet[1] == 10 ||
                (octet[1] == 172 && octet[2] >= 16 && octet[2] <= 31) ||
                (octet[1] == 192 && octet[2] == 168)) print addr
        }'
}

docker compose version >/dev/null
project=storm-spotter-suite
label="com.docker.compose.project=$project"
containers=$(docker ps -aq --filter "label=$label")
volumes=$(docker volume ls -q --filter "label=$label")
if [ -n "$containers$volumes" ] || [ -e "$project" ]; then
    echo "Existing $project installation or directory. Follow the upgrade guide." >&2
    exit 1
fi

bind=127.0.0.1
if [ "$local_only" = false ]; then
    address=$(lan_address)
    if [ -n "$address" ]; then
        bind=$address
        echo "Using $bind for HTTP ports 8000 and 8001. Restrict both ports to trusted devices."
    else
        echo "No suitable private IPv4 address detected. Using localhost only." >&2
    fi
fi

umask 077
mkdir "$project"
cd "$project"
file=docker-compose.deploy.yml
curl -fsSL "https://raw.githubusercontent.com/nz2o/Storm-Spotter-Suite/main/$file" -o "$file"
cat > .env <<EOF
APP_IMAGE=ghcr.io/nz2o/storm-spotter-suite:$channel
DB_IMAGE=ghcr.io/nz2o/storm-spotter-suite/db:$channel
PUBLIC_BIND=$bind
ADMIN_BIND=$bind
EOF
if [ -n "$profiles" ]; then
    echo "COMPOSE_PROFILES=$profiles" >> .env
fi
if [ "$bind" != 127.0.0.1 ]; then
    echo "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,$bind" >> .env
fi

# Compose gives exported variables precedence over the new installation's defaults.
unset APP_IMAGE DB_IMAGE PUBLIC_BIND ADMIN_BIND HOST_PORT ADMIN_HOST_PORT COMPOSE_PROFILES
docker compose -p "$project" -f "$file" config --quiet
docker compose -p "$project" -f "$file" pull
docker compose -p "$project" -f "$file" up -d --wait
echo "Open http://$bind:8001/setup/ to set up the site."
echo "Public site: http://$bind:8000"
if [ "$bind" = 127.0.0.1 ]; then
    echo "Use a browser on the Docker host or an SSH tunnel."
fi
echo "Read the one-time code locally with:"
echo "cd $project && docker compose -p $project -f $file logs migrate | grep -A1 'FIRST-TIME SETUP'"
