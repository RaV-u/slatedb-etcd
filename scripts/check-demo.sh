#!/bin/sh
# Run the "Try it in five minutes" steps of README.md against a published image.
# Usage: SLATEDB_ETCD_IMAGE=ghcr.io/slatedb/slatedb-etcd:<tag> scripts/check-demo.sh
# The script never builds the image, so it fails if the image cannot be pulled.
# It removes the demo cluster and its data when it ends.
set -eu

cd "$(dirname "$0")/.."

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        docker compose ps -a || true
        docker compose logs --no-color --tail 100 || true
    fi
    docker compose down -v
    exit "$status"
}
trap cleanup EXIT

# Wait up to 120 s until a command succeeds.
until_ok() {
    deadline=$(($(date +%s) + 120))
    until "$@" >/dev/null 2>&1; do
        if [ "$(date +%s)" -ge "$deadline" ]; then
            echo "timed out: $*" >&2
            return 1
        fi
        sleep 2
    done
}

# Read a key on one member and require one value.
get() {
    value=$(docker compose exec -T "$1" etcdctl get --print-value-only "$2")
    if [ "$value" != "$3" ]; then
        echo "$1: $2 is '$value', expected '$3'" >&2
        return 1
    fi
}

docker compose up -d --no-build
until_ok docker compose exec -T member-1 etcdctl endpoint health
docker compose exec -T member-1 etcdctl put hello world
get member-2 hello world

docker compose stop member-3
docker compose exec -T member-1 etcdctl put still working
docker compose start member-3
until_ok get member-3 still working
echo "The README demo works with ${SLATEDB_ETCD_IMAGE:-the default image}."
