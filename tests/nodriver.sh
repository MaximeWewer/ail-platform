#!/bin/bash
# Test the nodriver image on local pages, without Internet, as hardened as in Kubernetes.
set -euo pipefail
cd "$(dirname "$0")/.."

image=${NODRIVER_IMAGE:-ail-platform/nodriver:test}
site=python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
name=nodriver-smoke
work=$(mktemp -d)

cleanup() {
    docker rm -f "$name-site" "$name-service" "$name-strict" "$name-forum" "$name-member" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

filler=$(printf 'text %.0s' {1..100})
echo "<title>Forum</title><p id=p>before</p><script>p.textContent='after '+(navigator.webdriver?'robot':'browser')</script>$filler" > "$work/ok.html"
echo "<title>Just a moment...</title><script>window._cf_chl_opt={}</script>$filler" > "$work/challenge.html"
echo "<title>Attention Required! | Cloudflare</title>$filler" > "$work/blocked.html"
echo "<title>DDoS-Guard</title><script>setTimeout(()=>location='ok.html',5000)</script>$filler" > "$work/wait.html"
echo "<title>Forum</title><script>if(document.cookie.includes('b=1'))location='ok.html'</script><button onclick=\"document.cookie='b=1';location='ok.html'\">Verify Humanity</button>$filler" > "$work/button.html"
echo "<title>Forum | Verify Humanity</title><script>if(document.cookie.includes('a=1'))location='ok.html'</script><altcha-widget><input type=checkbox onclick=\"document.cookie='a=1';setTimeout(()=>location='ok.html',500)\"></altcha-widget>$filler" > "$work/altcha.html"
echo "<title>Forum - Login</title><input type=password><altcha-widget><input type=checkbox></altcha-widget>$filler" > "$work/form.html"
printf '#!/bin/sh\nsleep 8\nexec /usr/bin/chromium "$@"\n' > "$work/slow"
chmod -R a+rX "$work"
chmod 755 "$work/slow"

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
capture --direct --timeout 30 --click "verify humanity" "$url/wait.html" "$url/button.html" > "$work/6" &
capture --direct --timeout 30 "$url/altcha.html" "$url/form.html" > "$work/7" &
wait
expect "$(sed -n 1p "$work/6")" '"status": "ok", "clicks": 0.*after browser'
expect "$(sed -n 2p "$work/6")" '"status": "ok", "clicks": 1.*after browser'
expect "$(sed -n 1p "$work/7")" '"status": "ok", "clicks": 1.*after browser'
expect "$(sed -n 2p "$work/7")" '"status": "ok", "clicks": 0.*Login'
expect "$(cat "$work/1")" '"status": "ok".*after browser'
expect "$(sed -n 1p "$work/2")" '"status": "challenge"'
expect "$(sed -n 2p "$work/2")" '"status": "blocked"'

# A browser that starts slowly.
expect "$(docker run --rm --network "$name" --user 65532:65532 --tmpfs /tmp:mode=1777,nosuid,nodev -v "$work:/www:ro" \
    -e BROWSER=/www/slow "$image" --direct --timeout 30 "$url/ok.html")" '"status": "ok".*after browser'

# A proxy that does not answer must never lead to a direct request.
before=$(docker logs "$name-site" 2>&1 | grep -c GET)
expect "$(capture --proxy "socks5://$name-site:9050" --timeout 15 "$url/ok.html")" '"status": "error"'
after=$(docker logs "$name-site" 2>&1 | grep -c GET)
[ "$before" = "$after" ] || { echo "the page was read without the proxy"; exit 1; }

# The service: one page at a time, never without the proxy unless it is allowed to.
docker run -d --name "$name-service" --network "$name" --read-only --user 65532:65532 --cap-drop ALL \
    --security-opt no-new-privileges --tmpfs /tmp:mode=1777,nosuid,nodev -e ALLOW_DIRECT=true "$image" \
    --serve 7200 --proxy "socks5://$name-site:9050" --timeout 20 >/dev/null
docker run -d --name "$name-strict" --network "$name" "$image" --serve 7200 --proxy "socks5://$name-site:9050" >/dev/null
ask() { # <container> <body>
    docker run -i --rm --network "$name" "$site" python - "$@" <<'EOF'
import sys, time, urllib.request, urllib.error
for _ in range(40):
    try:
        urllib.request.urlopen(f"http://{sys.argv[1]}:7200/health", timeout=3); break
    except OSError:
        time.sleep(0.5)
try:
    print(urllib.request.urlopen(f"http://{sys.argv[1]}:7200/capture", sys.argv[2].encode(), timeout=120).read().decode())
except urllib.error.HTTPError as e:
    print(e.code)
EOF
}
ask "$name-service" "{\"url\": \"$url/ok.html\", \"direct\": true}" > "$work/3" &
ask "$name-strict" "{\"url\": \"$url/ok.html\", \"direct\": true}" > "$work/4" &
ask "$name-strict" '{"url": "file:///etc/passwd"}' > "$work/5" &
wait
expect "$(cat "$work/3")" '"status": "ok".*after browser'
expect "$(cat "$work/4")" '^403$'
expect "$(cat "$work/5")" '^400$'
# The cookies of the first visit are kept, and the browser leaves nothing running.
expect "$(ask "$name-service" "{\"url\": \"$url/ok.html\", \"direct\": true}")" '"status": "ok"'
expect "$(docker exec "$name-service" sh -c 'ls /tmp/profiles | wc -l; cat /proc/[0-9]*/comm 2>/dev/null | grep -c chrom' | tr '\n' ' ')" '^1 0 '

# The accounts: one login, a session kept between two browsers, and nothing for another site.
forum="http://$name-forum"
mkdir "$work/accounts"
for account in good bad; do
    printf '%s/\n' "$forum" > "$work/accounts/$account.url"
    printf 'bob\n' > "$work/accounts/$account.username"
done
printf "p\"a'ss</x>\n" > "$work/accounts/good.password"
printf 'wrong\n' > "$work/accounts/bad.password"
chmod -R a+rX "$work"
docker run -d --name "$name-forum" --network "$name" -v "$PWD/tests/forum.py:/forum.py:ro" "$site" python /forum.py >/dev/null
docker run -d --name "$name-member" --network "$name" --read-only --user 65532:65532 --cap-drop ALL \
    --security-opt no-new-privileges --tmpfs /tmp:mode=1777,nosuid,nodev -e ALLOW_DIRECT=true \
    -v "$work/accounts:/accounts:ro" "$image" \
    --serve 7200 --proxy "socks5://$name-forum:1080" --timeout 45 --accounts /accounts >/dev/null
member() { ask "$name-member" "{\"url\": \"$1\", \"account\": \"$2\"${3:-}}"; }
expect "$(member "$forum/a" good)" '"status": "ok".*for the members'
expect "$(member "$forum/b" good)" '"status": "ok".*for the members'
# A check at the door of a member who is still logged in: no other login, and its pass is kept.
expect "$(member "$forum/door" good)" '"status": "ok", "clicks": 1.*for the members'
expect "$(member "$forum/door" good)" '"status": "ok", "clicks": 0.*for the members'
expect "$(member "$forum/a" bad)" '"status": "login"'
expect "$(member "$forum/a" bad)" '"status": "login"'
expect "$(docker logs "$name-forum" | tr '\n' ' ')" '^login accepted login refused $'
expect "$(member "$url/ok.html" good)" '^400$'
expect "$(member "$forum/a" good ', "direct": true')" '^400$'
expect "$(member "$forum/a" ../good)" '^400$'
if docker logs "$name-member" 2>&1 | grep -qE "ss</x>|wrong"; then echo "a password is in the logs"; exit 1; fi

# The way out is always an explicit choice.
if docker run --rm "$image" "$url/ok.html" >/dev/null 2>&1; then echo "no proxy was accepted"; exit 1; fi
echo "nodriver: ok"
