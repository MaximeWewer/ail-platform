#!/bin/bash
# Start the whole stack, test it, then remove it with its volumes.
#
#   tests/run.sh [--tor]
#
# --tor also captures two pages of the Tor project, so it needs Internet. The
# images come from AIL_IMAGE, LACUS_WEB_IMAGE, LACUS_CAPTURE_IMAGE and TOR_IMAGE.
set -euo pipefail
cd "$(dirname "$0")/.."

compose() { docker compose -p ail-smoke -f compose.yaml -f tests/compose.jwt.yaml "$@"; }

cleanup() {
    local code=$?
    set +e
    if [ "$code" -ne 0 ]; then compose ps -a; compose logs --tail 60; fi
    compose down -v >/dev/null 2>&1
    exit "$code"
}
trap cleanup EXIT

for image in $(compose config --images | grep -E 'ail-framework|lacus|tor' | sort -u); do
    for tool in /bin/sh /bin/bash /usr/bin/pip /usr/bin/apt; do
        # Docker exits with 127 when the program does not exist.
        code=0; docker run --rm --entrypoint "$tool" "$image" --version >/dev/null 2>&1 || code=$?
        if [ "$code" -ne 127 ]; then echo "$image contains $tool"; exit 1; fi
    done
done

compose up -d
compose exec -T workers /usr/bin/python3 -W ignore - "$@" < tests/smoke.py

# Every module must stay up.
sleep 30
if compose logs --no-log-prefix workers | grep -B 25 -E '^\[launcher\] .* exited with'; then
    echo "some modules stopped"; exit 1
fi
