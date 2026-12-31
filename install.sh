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
pg_half=false
for option in "$@"; do
    case "$option" in
        --local-only) local_only=true ;;
        --no-aprs) profiles= ;;
        --tiger) tiger=true ;;
        --postgres-half-ram) pg_half=true ;;
        *)
            echo "Usage: sh install.sh [dev|latest] [--local-only] [--no-aprs] [--tiger] [--postgres-half-ram]" >&2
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

# A containerized Docker host can report the physical server's RAM. Include
# visible ancestor limits (cgroup v2 and v1) when sizing the database.
memory_limits() {
    awk '/^MemTotal:/ { printf "%.0f\n", $2 * 1024 }' /proc/meminfo
    while IFS=: read -r hierarchy controllers path; do
        case ",$controllers," in
            ,,) root=/sys/fs/cgroup; file=memory.max ;;
            *,memory,*) root=/sys/fs/cgroup/memory; file=memory.limit_in_bytes ;;
            *) continue ;;
        esac
        dir=$root${path%/}
        while :; do
            if [ -r "$dir/$file" ]; then
                cat "$dir/$file"
            fi
            [ "$dir" != "$root" ] || break
            dir=${dir%/*}
        done
    done < /proc/self/cgroup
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

if [ "$pg_half" = true ]; then
    memory=$(docker info --format '{{.MemTotal}} {{.MemoryLimit}}')
    case "$memory" in
        *" true") total=${memory% true} ;;
        *) echo "Docker memory limits are unavailable. Omit --postgres-half-ram." >&2; exit 1 ;;
    esac
    total_mib=$(memory_limits | awk -v total="$total" '
        /^[0-9]+$/ && $1 + 0 < total + 0 { total = $1 }
        END { print int(total / 1048576) }')
    budget=$((total_mib / 2))
    if [ "$budget" -lt 1024 ]; then
        echo "Cannot verify at least 1 GiB for PostgreSQL. Check Docker and host RAM." >&2
        exit 1
    fi
    echo "Detected RAM: $total_mib MiB. App, workers, Redis and OS share $((total_mib - budget)) MiB if PostgreSQL reaches its limit."
    case "$profiles" in
        aprs*)
            if [ "$total_mib" -lt 8192 ]; then
                echo "Warning: the whole stack with APRS requires 8 GiB minimum. Increase RAM or use --no-aprs." >&2
            elif [ "$total_mib" -lt 12288 ]; then
                echo "With APRS enabled, 12 GiB or more is recommended for the whole stack."
            fi
            ;;
    esac
    echo "PostgreSQL container limit: $budget MiB. Shared buffers: $((budget / 4)) MiB."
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
if [ "$pg_half" = true ]; then
    cat >> .env <<EOF
PG_MEMORY_LIMIT=${budget}m
PG_SHARED_BUFFERS=$((budget / 4))MB
PG_EFFECTIVE_CACHE_SIZE=$((budget * 3 / 4))MB
EOF
    unset PG_MEMORY_LIMIT PG_SHARED_BUFFERS PG_EFFECTIVE_CACHE_SIZE
fi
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
