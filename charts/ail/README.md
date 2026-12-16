# ail

AIL framework, with Kvrocks, Valkey and Meilisearch. Distroless, non-root, no access to Internet by default.

```bash
kubectl create namespace ail
kubectl -n ail create secret generic ail-secrets \
  --from-literal=ail-secret="$(openssl rand -hex 32)" \
  --from-literal=meilisearch-key="$(openssl rand -hex 24)"

helm install ail oci://ghcr.io/maximewewer/charts/ail -n ail \
  --set secret.existingSecret=ail-secrets \
  --set lacus.url=http://lacus.lacus.svc.cluster.local:7100
```

Without `secret.existingSecret`, the chart generates the Secret. **Do not rely on it with Argo CD**: it renders the chart without access to the cluster, and would change the passwords at each synchronisation.

## What runs

| Workload | Content |
| --- | --- |
| `ail` | One pod: web server and modules, which share the same volume |
| `ail-kvrocks` | Main database |
| `ail-valkey` | Queues and cache, lost at restart |
| `ail-meilisearch` | Full text search, optional |

- Every pod writes its own `core.cfg` from the Secret. To change the configuration, use `config`.
- Every pod follows the `restricted` Pod Security Standard.
- AIL has **no access to Internet** by default. A ZMQ feed, a remote AIL or a mail server needs a rule in `networkPolicy.extraEgress`.
- AIL only speaks plain HTTP: set `ingress.tlsSecretName`, or use a gateway that adds TLS.

## Network policy

Reach the web interface from an ingress controller:

```yaml
networkPolicy:
  ingressFrom:
    - namespaceSelector:
        matchLabels: {kubernetes.io/metadata.name: ingress-nginx}
```

## Synchronisation with other AIL servers

Off by default. Add a worker with the `sync` group, the certificate of the server, and the certificates of the remote servers:

```yaml
workers:
  sync:
    run: [sync]
    resources: {}
extraEnv:
  - {name: AIL_SYNC_CERT_DIR, value: /sync}
  - {name: AIL_SYNC_CA_FILE, value: /sync/ca.crt}
extraVolumes:
  - name: sync
    secret: {secretName: ail-sync} # keys: server.crt, server.key, ca.crt
extraVolumeMounts:
  - {name: sync, mountPath: /sync, readOnly: true}
```

The server listens on port 4443: add a Service and network policy rules for it.

## Backup

Back up the volumes `data-ail-0` and `data-ail-kvrocks-0`, and the Secret. Without the Secret, Kvrocks refuses AIL. The Meilisearch index can be rebuilt.

## Upgrade

The `init` container applies the AIL updates to the database before the modules start. Take a snapshot of the volumes first: there is no way back.

## Values

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| affinity | object | `{}` |  |
| commonLabels | object | `{}` | Labels added to every resource |
| config | object | `{}` | Overrides of `core.cfg`, by section |
| dns | string | `""` | Resolver of the domains found by AIL. Empty = the DNS of the cluster |
| extraEnv | list | `[]` | Environment variables added to the AIL containers |
| extraVolumeMounts | list | `[]` | Volume mounts added to the AIL containers |
| extraVolumes | list | `[]` | Volumes added to the AIL pod |
| fullnameOverride | string | `""` | Override the full name of the resources |
| global.storageClass | string | `""` | Default storage class of every volume. Empty = the one of the cluster |
| image.digest | string | `""` | Wins over the tag |
| image.pullPolicy | string | `"IfNotPresent"` |  |
| image.repository | string | `"ghcr.io/maximewewer/ail-framework"` |  |
| image.tag | string | `""` | Defaults to the appVersion of the chart |
| imagePullSecrets | list | `[]` |  |
| ingress.annotations | object | `{}` |  |
| ingress.className | string | `""` |  |
| ingress.enabled | bool | `false` |  |
| ingress.host | string | `"ail.example.com"` |  |
| ingress.tlsSecretName | string | `""` | Secret holding the TLS certificate. AIL itself only speaks plain HTTP |
| jwt.audience | string | `""` | Expected `aud` claim. With Teleport, the URI of the application |
| jwt.header | string | `"Teleport-Jwt-Assertion"` | Header that holds the token |
| jwt.issuer | string | `""` | Expected `iss` claim |
| jwt.jwksUrl | string | `""` | Public keys of the proxy, such as https://teleport.example.com/.well-known/jwks.json |
| jwt.roles | object | `{}` | AIL role (`admin`, `org_admin`, `user`, `user_no_api`, `read_only`) of each role of the proxy |
| kvrocks.image.digest | string | `"sha256:a1e99b3653fb900d5a17b80a9487f74079edc6d5e9b70e3103c01cbfc0d5146a"` |  |
| kvrocks.image.repository | string | `"apache/kvrocks"` |  |
| kvrocks.image.tag | string | `"2.17.0"` |  |
| kvrocks.persistence.size | string | `"200Gi"` |  |
| kvrocks.persistence.storageClass | string | `""` |  |
| kvrocks.resources.limits.memory | string | `"12Gi"` |  |
| kvrocks.resources.requests.cpu | string | `"500m"` |  |
| kvrocks.resources.requests.memory | string | `"5Gi"` |  |
| lacus.namespace | string | `"lacus"` | Namespace of Lacus, opened in the network policy |
| lacus.url | string | `""` | URL of Lacus, such as http://lacus.lacus.svc.cluster.local:7100. Empty = keep the one set in the interface |
| meilisearch.enabled | bool | `true` | Full text search |
| meilisearch.image.digest | string | `"sha256:886ac790377daf1aa13a837c59591bd763c3d4917c22e098fa86d684dfdba9e3"` |  |
| meilisearch.image.repository | string | `"getmeili/meilisearch"` |  |
| meilisearch.image.tag | string | `"v1.60.1"` |  |
| meilisearch.maxIndexingMemory | string | `"4Gb"` | Memory used by the indexing. Without it, Meilisearch takes two thirds of the node |
| meilisearch.maxIndexingThreads | int | `4` |  |
| meilisearch.persistence.size | string | `"100Gi"` |  |
| meilisearch.persistence.storageClass | string | `""` |  |
| meilisearch.resources.limits.memory | string | `"8Gi"` |  |
| meilisearch.resources.requests.cpu | string | `"250m"` |  |
| meilisearch.resources.requests.memory | string | `"1Gi"` |  |
| nameOverride | string | `""` | Override the chart name in the labels |
| networkPolicy.enabled | bool | `true` | Isolate every component. AIL then only reaches its databases, Lacus and the DNS |
| networkPolicy.extraEgress | list | `[]` | Egress rules added to AIL: ZMQ feed, remote AIL, MISP, mail server |
| networkPolicy.ingressFrom | list | `[]` | Who may reach the web interface and its API, as NetworkPolicy peers. Empty = the namespace of the release |
| nodeSelector | object | `{}` |  |
| persistence.size | string | `"800Gi"` | Items, captures and files |
| persistence.storageClass | string | `""` |  |
| podAnnotations | object | `{}` |  |
| podSecurityContext | object | `{"fsGroup":65532,"fsGroupChangePolicy":"OnRootMismatch","runAsGroup":65532,"runAsNonRoot":true,"runAsUser":65532,"seccompProfile":{"type":"RuntimeDefault"}}` | Applied to every pod |
| priorityClassName | string | `""` |  |
| secret.existingSecret | string | `""` | Secret with the keys `ail-secret` (32 characters or more) and `meilisearch-key` (16 or more). Required with Argo CD or `helm template`, which would draw new values at each rendering |
| securityContext | object | `{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]},"readOnlyRootFilesystem":true}` | Applied to every container |
| serviceAccount.create | bool | `true` |  |
| serviceAccount.name | string | `""` |  |
| tolerations | list | `[]` |  |
| valkey.image.digest | string | `"sha256:bed06242130285d540e3ab29a3a4128b72a05aeef0753d89320d5c1bd9a3998f"` |  |
| valkey.image.repository | string | `"valkey/valkey"` |  |
| valkey.image.tag | string | `"8.1-alpine"` |  |
| valkey.resources.limits.memory | string | `"4Gi"` |  |
| valkey.resources.requests.cpu | string | `"250m"` |  |
| valkey.resources.requests.memory | string | `"512Mi"` |  |
| web.resources.limits.memory | string | `"2Gi"` |  |
| web.resources.requests.cpu | string | `"250m"` |  |
| web.resources.requests.memory | string | `"512Mi"` |  |
| web.service.port | int | `7000` |  |
| web.service.type | string | `"ClusterIP"` |  |
| workers | object | see `values.yaml` | Containers running the modules. `run` takes groups (`importers`, `crawler`, `modules`, `images`, `trackers`, `sync`) or scripts. They share the pod of the web server, because they share its volume |
