#!/bin/bash
# Test the nodriver image on local pages, without Internet, as hardened as in Kubernetes.
set -euo pipefail

image=${NODRIVER_IMAGE:-ail-platform/nodriver:test}
site=python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
name=nodriver-smoke
work=$(mktemp -d)

cleanup() {
    docker rm -f "$name-site" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

filler=$(printf 'text %.0s' {1..100})
echo "<title>Forum</title><p id=p>before</p><script>p.textContent='after '+(navigator.webdriver?'robot':'browser')</script>$filler" > "$work/ok.html"
echo "<title>Just a moment...</title><script>window._cf_chl_opt={}</script>$filler" > "$work/challenge.html"
echo "<title>Attention Required! | Cloudflare</title>$filler" > "$work/blocked.html"
chmod -R a+rX "$work"

docker network create --internal "$name" >/dev/null
docker run -d --name "$name-site" --network "$name" -v "$work:/www:ro" "$site" \
    python -u -m http.server -d /www 80 >/dev/null

capture() {
    docker run --rm --network "$name" --read-only --user 65532:65532 --cap-drop ALL \
        --security-opt no-new-privileges --tmpfs /tmp:mode=1777,nosuid,nodev "$image" "$@" || true
}
expect() { # <text> <pattern>
    grep -qE "$2" <<< "$1" || { echo "expected $2, got: $1"; exit 1; }
}

url="http://$name-site"
# The three browsers do not depend on each other.
capture --direct --timeout 30 "$url/ok.html" > "$work/1" &
capture --direct --timeout 6 "$url/challenge.html" "$url/blocked.html" > "$work/2" &
wait
expect "$(cat "$work/1")" '"status": "ok".*after browser'
expect "$(sed -n 1p "$work/2")" '"status": "challenge"'
expect "$(sed -n 2p "$work/2")" '"status": "blocked"'

# A proxy that does not answer must never lead to a direct request.
before=$(docker logs "$name-site" 2>&1 | grep -c GET)
expect "$(capture --proxy "socks5://$name-site:9050" --timeout 15 "$url/ok.html")" '"status": "error"'
after=$(docker logs "$name-site" 2>&1 | grep -c GET)
[ "$before" = "$after" ] || { echo "the page was read without the proxy"; exit 1; }

# The way out is always an explicit choice.
if docker run --rm "$image" "$url/ok.html" >/dev/null 2>&1; then echo "no proxy was accepted"; exit 1; fi
echo "nodriver: ok"
