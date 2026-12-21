#!/bin/bash
# Install both charts in a temporary kind cluster that enforces the "restricted"
# Pod Security Standard, then test them. Same options and images as tests/run.sh.
#
#   tests/kind.sh [--tor]      KEEP=1 keeps the cluster
set -euo pipefail
cd "$(dirname "$0")/.."

cluster=ail-platform-test
GVISOR_VERSION=20261207.4
GVISOR_SHA512=acef18193eb7922ce0b3eb04c8b958779a34eec4f198ad00e16774930c80ce9ddd999fa3e2f34bbe8323c51c9688a98ba063baa835b75e95ec56e7f6302332c9
# Never touch the kubeconfig of the user.
KUBECONFIG=$(mktemp)
export KUBECONFIG

cleanup() {
    local code=$?
    set +e
    if [ "$code" -ne 0 ]; then
        kubectl get pods -A -o wide || true
        for ns in ail lacus; do
            kubectl -n "$ns" get events --sort-by=.lastTimestamp | tail -20 || true
            kubectl -n "$ns" logs -l "app.kubernetes.io/instance=$ns" --all-containers --prefix --tail=30 || true
        done
    fi
    if [ -z "${KEEP:-}" ]; then
        kind delete cluster --name "$cluster" >/dev/null 2>&1
        rm -f "$KUBECONFIG"
    else
        echo "export KUBECONFIG=$KUBECONFIG"
    fi
    exit "$code"
}
trap cleanup EXIT

image() { # <helm prefix> <image>
    echo "--set $1.repository=${2%:*} --set-string $1.tag=${2##*:}"
}

kind create cluster --name "$cluster" --wait 120s
for i in "$AIL_IMAGE" "$LACUS_WEB_IMAGE" "$LACUS_CAPTURE_IMAGE" "$TOR_IMAGE" "$NODRIVER_IMAGE"; do
    docker save "$i" | docker exec -i "$cluster-control-plane" ctr -n k8s.io images import - >/dev/null
done

# Lacus runs in a gVisor sandbox, as advised in its README. tests/run.sh covers the default runtime.
gvisor=$(mktemp -d)
curl -fsSL -o "$gvisor/gvisor.tar.bz2" \
    "https://storage.googleapis.com/gvisor/releases/release/$GVISOR_VERSION/x86_64/gvisor.tar.bz2"
echo "$GVISOR_SHA512  $gvisor/gvisor.tar.bz2" | sha512sum -c --quiet
bunzip2 -c "$gvisor/gvisor.tar.bz2" | docker exec -i "$cluster-control-plane" tar -x -C /usr/local/bin
rm -rf "$gvisor"
docker exec -i "$cluster-control-plane" sh -c 'cat >> /etc/containerd/config.toml && systemctl restart containerd' <<'EOF'

[plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runsc]
  runtime_type = 'io.containerd.runsc.v1'
  pod_annotations = ['dev.gvisor.spec.mount.*']
EOF
kubectl wait --for=condition=Ready node --all --timeout=60s
kubectl apply -f - <<'EOF'
apiVersion: node.k8s.io/v1
kind: RuntimeClass
metadata: {name: gvisor}
handler: runsc
EOF

for ns in ail lacus; do
    kubectl create namespace "$ns"
    kubectl label namespace "$ns" pod-security.kubernetes.io/enforce=restricted
done

# shellcheck disable=SC2046
helm install lacus charts/lacus -n lacus -f charts/lacus/ci/default-values.yaml --wait --timeout 10m \
    --set runtimeClassName=gvisor \
    $(image image.web "$LACUS_WEB_IMAGE") $(image image.capture "$LACUS_CAPTURE_IMAGE") $(image tor.image "$TOR_IMAGE") \
    $(image browser.image "$NODRIVER_IMAGE")
# shellcheck disable=SC2046
helm install ail charts/ail -n ail -f charts/ail/ci/default-values.yaml --wait --timeout 15m \
    -f tests/kind-jwt-values.yaml -f tests/kind-forums-values.yaml $(image image "$AIL_IMAGE")
helm test lacus -n lacus --timeout 5m
helm test ail -n ail --timeout 5m

kubectl -n lacus exec deploy/lacus -c capture -- /usr/bin/python3 -c \
    "import platform, sys; print('lacus kernel:', platform.release()); sys.exit('gvisor' not in platform.release())"

# The test runs in a pod whose only way out is Lacus.
kubectl -n ail exec -i ail-0 -c modules -- /usr/bin/python3 -W ignore - --local "$@" < tests/smoke.py

# The browser, under gVisor too: it answers to AIL, through Tor, and refuses to go without it.
kubectl -n ail exec -i ail-0 -c forums -- /usr/bin/python3 -W ignore - "$@" <<'EOF'
import os, sys, urllib.error
sys.path[:0] = [os.environ['AIL_HOME'], os.environ['AIL_BIN']]
import forums
try:
    forums.from_browser('https://check.torproject.org/', True)
    sys.exit('the browser went out without the proxy')
except urllib.error.HTTPError as e:
    assert e.code == 403, e
if '--tor' in sys.argv:
    for _ in range(3):
        page, error = forums.from_browser('https://check.torproject.org/', False)
        if page:
            break
    assert 'Congratulations' in page, error or page[:300]
print('browser: ok')
EOF
for pod in ail/ail-0/modules lacus/deploy/lacus/capture lacus/deploy/lacus-browser/browser; do
    ns=${pod%%/*}; container=${pod##*/}; target=${pod#*/}; target=${target%/*}
    python=/usr/bin/python3
    if [ "$container" = browser ]; then python=python3; fi
    if kubectl -n "$ns" exec "$target" -c "$container" -- "$python" -c \
        "import socket; socket.create_connection(('1.1.1.1', 443), 5)" 2>/dev/null; then
        echo "$pod reaches Internet"; exit 1
    fi
done
echo "network policies: ok, no direct access to Internet"

sleep 30
if kubectl get pods -A -o json | jq -e '[.items[] | select(.metadata.namespace == "ail" or .metadata.namespace == "lacus")
    | .status.containerStatuses[]? | select(.restartCount > 0) | .name] | length > 0' >/dev/null; then
    echo "some containers restarted"; kubectl get pods -A; exit 1
fi
echo "kind test passed"
