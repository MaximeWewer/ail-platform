# lacus

Lacus, the capture service of the AIL project, with Chromium, Firefox and Tor. Distroless, non-root, Tor as its only way out.

```bash
helm install lacus oci://ghcr.io/maximewewer/charts/lacus -n lacus --create-namespace \
  --set runtimeClassName=gvisor
```

Then give `http://lacus.lacus.svc.cluster.local:7100` to the `ail` chart.

## What runs

| Workload | Content |
| --- | --- |
| `lacus` | One pod: API, capture manager with Chromium and Firefox, and Valkey behind a unix socket |
| `lacus-tor` | Tor client |
| `lacus-browser` | Optional: a second browser, for the sites that check their visitors |

Captures stay in memory until they expire. Nothing but the state of Tor is written to a volume.

## Isolation

Lacus opens hostile pages, so the chart assumes that its browser will be compromised one day.

- **Tor is its only way out**, for ordinary sites too (`proxy.all`). A site that blocks Tor cannot be captured.
- Only the namespace of AIL reaches the API, which has no authentication.
- Tor cannot reach the ranges of `networkPolicy.blockedRanges`. **Add your own public prefixes to it.**
- `networkPolicy.flavor: cilium` also limits the DNS queries to the name of the proxy. Otherwise, a compromised browser can send data out through DNS names.
- **The browsers run without their own sandbox**: Playwright disables it. Set `runtimeClassName` to a sandboxed runtime such as gVisor, and use a dedicated node.

## Browser

Some sites show a page that checks the browser before the real one, and Lacus stops there. `browser.enabled: true` adds a browser that can pass some of these checks: the boxes of Cloudflare and ALTCHA, the pages that only ask to wait (DDoS-Guard, Anubis) and the button of a site. Not the captchas with images or text to copy. It reads one page at a time, and AIL only uses it for the forums that ask for it (`via: browser`).

- It is as isolated as Lacus: same proxy, same `runtimeClassName`, only the namespace of AIL reaches it.
- Some sites refuse every visitor from Tor. `browser.allowDirect: true` lets a request leave **without the proxy**, on ports 80 and 443 only, and never to `networkPolicy.blockedRanges`. The site then sees the address of your cluster: off by default, and each forum must also ask for it with `direct: true`.

### Accounts

Some MyBB forums only open to their members. `browser.accountsSecret` names a Secret, in the namespace of this chart, with three keys for each account:

```yaml
apiVersion: v1
kind: Secret
metadata: {name: forum-accounts, namespace: lacus}
stringData:
  example-forum.url: https://forum.example.org/   # the only site that receives the account
  example-forum.username: name
  example-forum.password: password
```

A forum then asks for it with `account: example-forum`. The browser logs in once and keeps the session until it restarts. It never writes on the forum, and an account never leaves without the proxy. After a refusal, it does not try again before a restart: check the account by hand first. The pages of a hostile site run in the same container: use an account and a password that serve nowhere else.

## gVisor

`runtimeClassName: gvisor` runs the whole pod in a gVisor sandbox. The charts are tested this way before each release of the images. The node needs `runsc` and `containerd-shim-runsc-v1`, and this containerd 2 configuration:

```toml
# /etc/containerd/conf.d/50-gvisor.toml, or at the end of config.toml
version = 3
[plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runsc]
  runtime_type = 'io.containerd.runsc.v1'
  # Lets the containers of the pod share the socket of Valkey. Lacus does not start without it.
  pod_annotations = ['dev.gvisor.spec.mount.*']
```

```yaml
apiVersion: node.k8s.io/v1
kind: RuntimeClass
metadata: {name: gvisor}
handler: runsc
```

When Cilium replaces kube-proxy, also set `socketLB.hostNamespaceOnly=true`. Otherwise, sandboxed pods reach neither the DNS nor any Service.

## Values

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| affinity | object | `{}` |  |
| browser.accountsSecret | string | `""` | Secret with the accounts of the forums, see [Accounts](#accounts) |
| browser.allowDirect | bool | `false` | Let a request ask for a page **without the proxy**: the site then sees the address of your cluster |
| browser.enabled | bool | `false` |  |
| browser.image.digest | string | `""` |  |
| browser.image.repository | string | `"ghcr.io/maximewewer/nodriver"` |  |
| browser.image.tag | string | `""` |  |
| browser.resources.limits.memory | string | `"3Gi"` |  |
| browser.resources.requests.cpu | string | `"250m"` |  |
| browser.resources.requests.memory | string | `"512Mi"` |  |
| browser.timeout | int | `90` | Maximum duration of a page, in seconds |
| capture.concurrent | int | `4` | Captures at the same time, about 2 GB of memory each |
| capture.expireResults | int | `36000` | Time during which a result can be fetched, in seconds. Results stay in memory |
| capture.maxRetries | int | `3` |  |
| capture.maxTime | int | `3600` | Maximum duration of a capture, in seconds |
| capture.resources.limits.memory | string | `"10Gi"` |  |
| capture.resources.requests.cpu | string | `"1"` |  |
| capture.resources.requests.memory | string | `"4Gi"` |  |
| capture.shmSize | string | `"2Gi"` | Size of /dev/shm, used by Chromium |
| commonLabels | object | `{}` | Labels added to every resource |
| fullnameOverride | string | `""` | Override the full name of the resources |
| image.capture | object | `{"digest":"","repository":"ghcr.io/maximewewer/lacus-capture","tag":""}` | Capture manager, with Chromium |
| image.pullPolicy | string | `"IfNotPresent"` |  |
| image.web | object | `{"digest":"","repository":"ghcr.io/maximewewer/lacus-web","tag":""}` | API |
| image.web.tag | string | `""` | Defaults to the appVersion of the chart |
| imagePullSecrets | list | `[]` |  |
| nameOverride | string | `""` | Override the chart name in the labels. The chart `ail` opens its network policy to `lacus` |
| networkPolicy.ailNamespace | string | `"ail"` | Namespace of AIL, the only one that reaches the API |
| networkPolicy.blockedRanges | list | `["10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","100.64.0.0/10","169.254.0.0/16","127.0.0.0/8"]` | Ranges that neither Tor nor Lacus may reach. Add your own public prefixes |
| networkPolicy.clusterDomain | string | `"cluster.local"` | Domain of the cluster |
| networkPolicy.enabled | bool | `true` | Isolate Lacus, its browser and Tor |
| networkPolicy.flavor | string | `"kubernetes"` | `kubernetes` or `cilium`. `cilium` also restricts the DNS queries of Lacus to the name of the proxy |
| nodeSelector | object | `{}` |  |
| podAnnotations | object | `{}` |  |
| podSecurityContext | object | `{"fsGroup":65532,"fsGroupChangePolicy":"OnRootMismatch","runAsGroup":65532,"runAsNonRoot":true,"runAsUser":65532,"seccompProfile":{"type":"RuntimeDefault"}}` | Applied to every pod |
| priorityClassName | string | `""` |  |
| proxy.all | bool | `true` | Send every capture through the proxy, not only the .onion ones. `false` opens Internet to the Lacus pod |
| proxy.egress | list | `[]` | Egress rule to this proxy, as NetworkPolicy egress rules |
| proxy.url | string | `""` | SOCKS5 proxy used when `tor.enabled` is `false` |
| runtimeClassName | string | `""` | RuntimeClass of the Lacus pod, such as `gvisor`. Recommended: Chromium runs without its own sandbox. gVisor needs some settings on the node, see the gVisor section. |
| securityContext | object | `{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]},"readOnlyRootFilesystem":true}` | Applied to every container |
| serviceAccount.create | bool | `true` |  |
| serviceAccount.name | string | `""` |  |
| tolerations | list | `[]` |  |
| tor.enabled | bool | `true` |  |
| tor.extraConfig | string | `""` | Lines added to torrc, such as bridges |
| tor.image.digest | string | `""` |  |
| tor.image.repository | string | `"ghcr.io/maximewewer/tor"` |  |
| tor.image.tag | string | `""` |  |
| tor.persistence.enabled | bool | `true` | Keep the same entry guards after a restart, which is safer |
| tor.persistence.size | string | `"1Gi"` |  |
| tor.persistence.storageClass | string | `""` |  |
| tor.resources.limits.memory | string | `"512Mi"` |  |
| tor.resources.requests.cpu | string | `"100m"` |  |
| tor.resources.requests.memory | string | `"128Mi"` |  |
| valkey.image.digest | string | `"sha256:bed06242130285d540e3ab29a3a4128b72a05aeef0753d89320d5c1bd9a3998f"` |  |
| valkey.image.repository | string | `"valkey/valkey"` |  |
| valkey.image.tag | string | `"8.1-alpine"` |  |
| valkey.maxmemory | string | `"5gb"` | Beyond it, the oldest results are dropped. Keep it below the memory limit |
| valkey.resources.limits.memory | string | `"6Gi"` |  |
| valkey.resources.requests.cpu | string | `"100m"` |  |
| valkey.resources.requests.memory | string | `"1Gi"` |  |
| web.resources.limits.memory | string | `"2Gi"` |  |
| web.resources.requests.cpu | string | `"100m"` |  |
| web.resources.requests.memory | string | `"512Mi"` |  |
| web.service.port | int | `7100` |  |
| web.service.type | string | `"ClusterIP"` |  |
