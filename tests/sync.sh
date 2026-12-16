#!/bin/bash
# Synchronisation between two AIL servers: "a" pushes the items tagged with a
# CVE to "b", over TLS with certificates that are checked.
#
#   AIL_IMAGE=... tests/sync.sh      KEEP=1 keeps the containers
set -euo pipefail
cd "$(dirname "$0")/.."

certs=$(mktemp -d)
KEY=$(openssl rand -hex 28)

compose() { # <a|b> <arguments>
    local peer=$1; shift
    local command="run sync modules/Mixer.py modules/Global.py"
    # An item is only sent once every module is done with it.
    if [ "$peer" = a ]; then command="run sync modules trackers importer/FeederImporter.py"; fi
    PEER_NAME="peer-$peer" PEER_CERTS="$certs/$peer" PEER_COMMAND="$command" \
        docker compose -p "ail-sync-$peer" -f compose.yaml -f tests/sync/compose.yaml "$@"
}

peer() { # <a|b> <step> [argument]
    local name=$1; shift
    compose "$name" exec -T -e "SYNC_KEY=$KEY" peer /usr/bin/python3 -W ignore - "$@" < tests/sync/peer.py
}

cleanup() {
    local code=$?
    set +e
    if [ -n "${KEEP:-}" ]; then echo "kept, certificates in $certs"; exit "$code"; fi
    for p in a b; do
        if [ "$code" -ne 0 ]; then compose "$p" logs --tail 60 peer; fi
        compose "$p" down -v >/dev/null 2>&1
    done
    docker network rm ail-sync-peers >/dev/null 2>&1
    rm -rf "$certs"
    exit "$code"
}
trap cleanup EXIT

for p in a b; do
    mkdir "$certs/$p"
    openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=peer-$p" -addext "subjectAltName=DNS:peer-$p" \
        -keyout "$certs/$p/server.key" -out "$certs/$p/server.crt" 2>/dev/null
done
# Each one only trusts the other.
cp "$certs/b/server.crt" "$certs/a/ca.crt"
cp "$certs/a/server.crt" "$certs/b/ca.crt"
# Read by the user of the container, test keys only.
chmod -R a+rX "$certs"

docker network create --internal ail-sync-peers >/dev/null
for p in a b; do compose "$p" up -d peer; done

A=$(peer a uuid | tail -1)
B=$(peer b uuid | tail -1)
peer a declare "$B" wss://peer-b:4443 send
peer b declare "$A" wss://peer-a:4443 receive
peer a ping "$B"
peer a send
peer b receive
peer a reject "$B"
echo "sync test passed"
