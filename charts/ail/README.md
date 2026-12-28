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
- AIL has **no access to Internet** by default, see [Internet access](#internet-access).
- AIL only speaks plain HTTP: set `ingress.tlsSecretName`, or use a gateway that adds TLS.

## Network policy

Reach the web interface from an ingress controller:

```yaml
networkPolicy:
  ingressFrom:
    - namespaceSelector:
        matchLabels: {kubernetes.io/metadata.name: ingress-nginx}
```

## Internet access

The sites that AIL crawls go through Lacus, which has its own rules. AIL itself calls a few online services. When the network drops a call, AIL waits for about two minutes, and the page or the module hangs.

| Name | Called | Without it |
| --- | --- | --- |
| `onion.ail-project.org` | Before each `.onion`, to skip the ones reported for child abuse. It receives their names | **No `.onion` is crawled**, unless `onionFilter` is off |
| `pssh.circl.lu` | After each site, when `passiveSsh` is on. It receives the name of every site | Ten seconds lost per site |
| `vulnerability.circl.lu` | When a page shows a CVE | No details |
| `rulezet.org`, `www.virustotal.com`, `blockchain.info` | On demand, from the interface | That button fails |

With Cilium, `networkPolicy.allowedDomains` opens HTTPS to these names only:

```yaml
networkPolicy:
  allowedDomains: [onion.ail-project.org, vulnerability.circl.lu]
```

`hubble observe --from-pod ail/ail-0 --verdict DROPPED` shows the refused calls. With another network plugin, use `networkPolicy.extraEgress`, which takes addresses. It is also the place for a ZMQ feed, a remote AIL or a mail server.

## MISP modules

In a graph, AIL can look up an object in online services: owner of a domain, known file, details of a CVE. It asks [misp-modules](https://github.com/MISP/misp-modules), which `mispModules` runs next to AIL. This is not a link to a MISP server: that one is set by each user, in their profile.

```yaml
mispModules:
  enabled: true
  allowedDomains: [hashlookup.circl.lu, ipasnhistory.circl.lu, onion.ail-project.org, pgp.circl.lu, rdap.org, vulnerability.circl.lu]
```

- A lookup starts when an analyst asks for it, and **sends the value to the service**.
- `modules` is applied at each start of AIL. The accounts that some modules need (`circl_passivedns`, `circl_passivessl`, `passive_ssh`) are set in the interface and kept.
- `rdap.org` only redirects to the registry of the domain or address: add the ones that you need, such as `rdap.nic.fr`, `rdap.verisign.com` or `rdap.db.ripe.net`.
- `dns` and `reversedns` ask the resolver of the cluster, or `dns`.

## Watch list

What AIL searches, and the sites that it reads, as values of the chart:

```yaml
watch:
  enabled: true
  list:
    searches:                         # shortcuts, turned into regexes
      domains: [example.com]          # with its subdomains and mail addresses
      prefixes: [192.0.2.0/24]        # IPv4, from /16 to /32
      asns: [64496]
      brands: [Example Corp]          # space, hyphen, underscore or nothing between the words
      texts: [srv-backup-01]          # exact text, in any case: hash, host name, mail address
    trackers:                         # the types of AIL, for the rest
      - {name: product, type: word, value: exampleproduct}
      - {name: stolen access, type: set, value: [vpn, password, example], min: 2}
      - {name: lookalikes, type: regex, value: '(?i)\bexamp[l1]e-[a-z]+\.com\b', objects: [title, item]}
      - {name: typosquatting, type: typosquatting, value: example.com}
      - {name: AWS keys, type: yara_default, value: api-keys/aws_api.yar, tags: [cloud]}
      - name: internal document
        type: yara
        objects: {decoded: {mimetypes: [text/plain]}, item: {}}
        value: |
          rule internal_document {
            strings: $a = "EXAMPLE CORP INTERNAL" nocase
            condition: $a
          }
    sources:
      sites:
        - https://www.example.org/
        - {url: https://www.example.net/news, frequency: 6h, depth: 1}
      telegram:                       # public preview of the channels, without an account
        frequency: 6h
        channels: [example]
        chats: false                  # true: read as chats by the container `chats`, see below
    forums:                           # read by the container `forums`, see below
      - {name: example-forum, url: https://forum.example.org/, sections: [Forum-Databases], frequency: 6h}
    options:
      onionFilter: true
      passiveSsh: false               # restart AIL after a change
      tag: watch                      # set on the objects that match
      userAgent: ""                   # empty = the one of AIL
```

### Trackers

| `type` | `value` |
| --- | --- |
| `word` | One word, letters and digits only |
| `set` | A list of words, `min` of them in the same object |
| `regex` | A Python regular expression |
| `typosquatting` | A domain: AIL computes its lookalikes, and compares the host names found in the items |
| `yara` | A YARA rule |
| `yara_default` | The path of a [rule shipped with AIL](https://github.com/ail-project/ail-yara-rules/tree/master/rules) |

`objects` limits a tracker to some types of objects, all by default:

| Object | Content |
| --- | --- |
| `item` | Text of a page, a paste or a file |
| `title` | Title of a page |
| `message` | Chat message, see [Chats](#chats) |
| `post` | Forum post. The first one starts with the title of its thread |
| `decoded` | File found encoded in an item (base64, hexadecimal...). Only text, except with YARA |
| `file-name` | Name of a file shared in a chat |
| `pgp` | Name or mail address of a PGP key |
| `ocr`, `qrcode`, `barcode` | Text read in an image. The watch list keeps no image: only for what comes from elsewhere |

AIL cannot track its other objects: domains, favicons, user names, IP addresses, cryptocurrency addresses, CVE... To find one, search its text in the items. An object can also have the filters of AIL: `{item: {sources: [...]}}`, `mimetypes` for `decoded`, `subtypes` for `pgp`.

### Rules

- `frequency` is `hourly`, `daily` (default), `weekly`, `monthly` or a number of hours. `depth` is the number of links followed, from 0 (default) to 2.
- The sites are read through Tor, as text: no screenshot is kept.
- Removing a line removes it from AIL, **with its matches**. Renaming a tracker does the same.
- A mistake in the list changes nothing in AIL: the log says why.
- To keep the list in a ConfigMap of your own, under the key `watch.yaml`, use `watch.existingConfigMap`.

What was applied, or refused: `kubectl -n ail logs ail-0 -c watch`.

## Forums

AIL has a **Forums** page, but its public code has no crawler for it. With `forums.enabled: true`, a container reads the forums of `watch.list.forums` and fills it: sections, threads, posts and authors. The trackers then search every post. **What anybody can read**, or a member with `account`. No image, no attachment, and nothing is ever written on a forum.

| Key | Content |
| --- | --- |
| `name` | Identifier in AIL: lower case letters, digits and hyphens. Changing it starts a new forum |
| `engine` | Software of the forum: `mybb` (default), or `breachforums` for the one of the last BreachForums |
| `url`, `sections` | Home page, ending with `/`, and the pages that list the threads, such as `Forum-Databases`, or `forums/databases` with `breachforums` |
| `frequency` | Hours between two visits, `6h` by default |
| `pages` | Pages of each section to read, 1 by default. The new threads always come first, up to where the last visit stopped, then the older pages with what is left of `maxThreads`: the history arrives over several visits, and each page is read once |
| `titles` | `true` opens no thread: the title, author, date and address of each new thread of the first `pages` pages. The first visit reads all of them, the next ones stop at a page without a new thread. Many more leaks seen, for far fewer pages read. `maxThreads` is then unused |
| `maxThreads`, `pause` | Threads read at each visit (30), the last created first, the others wait for the next one, and average seconds between two pages (20) |
| `dateFormat` | Dates of the forum, `%m-%d-%Y, %I:%M %p` by default. A post without a readable date is not imported, and the log says so |
| `utcOffset` | Hours between the clock of the forum and UTC, 0 by default. The bottom of the page often shows the time |
| `via` | `lacus` (default), or `browser` for a forum that checks its visitors: needs `browser.enabled` in the chart `lacus` |
| `click` | With `via: browser`, exact text of a button to press before the site opens, such as `Enter` |
| `account` | With `via: browser`, name of an account of the Secret `browser.accountsSecret` of the chart `lacus`. MyBB only, never with `direct` |
| `direct` | With `via: browser`, go **without the proxy** when it fails, until the end of the visit. Also needs `browser.allowDirect` |

- A new thread is read from its first page, then only its last page when it has new posts: a long thread is not complete.
- To search only the posts, use `objects: [post]` in a tracker.
- A forum that does not answer is asked again after an hour. One that refuses the visit (challenge, block, login page) is left alone for at least 24 hours.
- Results: `kubectl -n ail logs ail-0 -c forums`, or *Forums > Crawler status > Logs* in AIL.

## Chats

By default, the preview of a Telegram channel is captured like any site: one page, with its last twenty messages or so. A busy channel publishes more than that between two visits, and the rest is lost.

With `chats.enabled: true` and `sources.telegram.chats: true`, a container reads the messages one by one into the **Chats** page of AIL, with their date and the names of the files. It goes back to the last message that it knows, and the trackers search each message. The channels are then no longer captured as pages.

- Without an account, a group or a channel without a preview cannot be read, see [below](#with-a-telegram-account).
- `maxPages` (10) limits the pages read at each visit: the log says when messages were left out. `pause` (5) is the average number of seconds between two pages.
- The first visit reads one page only. The text and the names of the files are kept, not the images nor the files: a message without text gives its kind and its address. A forwarded message ends with the channel that it comes from.
- The author of a message is the channel itself, or the name that it signs with. The readers only write in the comments: `comments: [example]` names the channels of the list whose comments are read too, under their last five messages, with the names of their authors. They go into a chat of their own, `example-comments`, fifty comments at most for each message and visit. Most channels do not open them.
- Results: `kubectl -n ail logs ail-0 -c chats`.

### With a Telegram account

The groups, the channels without a preview and the private groups need an account. Use one made for this, with its own phone number and a password (two-step verification).

1. Create its API keys on [my.telegram.org](https://my.telegram.org), then open a session. The command asks for the code that Telegram sends:

   ```sh
   docker run --rm -it ghcr.io/maximewewer/ail-framework:<version> telegram-login
   ```

2. Put the keys and the session in a Secret. **The session opens the whole account**, without a code: end it in the settings of Telegram if it leaks.

   ```sh
   kubectl -n ail create secret generic telegram-account --from-literal=api-id=... --from-literal=api-hash=... --from-literal=session=...
   ```

3. List the groups:

   ```yaml
   chats: {enabled: true, existingSecret: telegram-account}
   watch:
     list:
       sources:
         telegram:
           chats: true
           channels: [example]                     # still without the account
           members: [examplegroup, -1001234567890] # with the account
   ```

- A public group or channel is given by its name, and read without joining it. A private one is given by its identifier: **join it by hand first**, from a Telegram application.
- It never joins, writes, downloads or marks as read. The authors are kept with their name and identifier, not their phone number.
- `maxPages` counts pages of twenty messages. What is left is read at the next visit, nothing is lost.
- The network policy opens the addresses of Telegram, which sees the one of the cluster. The members of a group do not.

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

The `init` container applies the AIL updates to the database before the modules start. Take a snapshot of the volumes first: there is no way back. Meilisearch upgrades its index by itself when it starts.

## Values

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| affinity | object | `{}` |  |
| chats.enabled | bool | `false` |  |
| chats.existingSecret | string | `""` | Secret of a Telegram account, for `sources.telegram.members`: keys `api-id`, `api-hash` and `session` |
| chats.resources.limits.memory | string | `"1Gi"` |  |
| chats.resources.requests.cpu | string | `"50m"` |  |
| chats.resources.requests.memory | string | `"256Mi"` |  |
| commonLabels | object | `{}` | Labels added to every resource |
| config | object | `{}` | Overrides of `core.cfg`, by section |
| dns | string | `""` | Resolver of the domains found by AIL. Empty = the DNS of the cluster |
| extraEnv | list | `[]` | Environment variables added to the AIL containers |
| extraVolumeMounts | list | `[]` | Volume mounts added to the AIL containers |
| extraVolumes | list | `[]` | Volumes added to the AIL pod |
| forums.browserUrl | string | `"http://lacus-browser.lacus.svc.cluster.local:7200"` | Address of the browser of the chart `lacus`, for the forums with `via: browser` |
| forums.enabled | bool | `false` |  |
| forums.resources.limits.memory | string | `"1Gi"` |  |
| forums.resources.requests.cpu | string | `"50m"` |  |
| forums.resources.requests.memory | string | `"256Mi"` |  |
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
| meilisearch.image.digest | string | `"sha256:b157ba34b1b66bd0a9bfe88a67b50bcd75048a33eea23d5b3a421b42de9fcc64"` |  |
| meilisearch.image.repository | string | `"getmeili/meilisearch"` |  |
| meilisearch.image.tag | string | `"v1.60.2"` |  |
| meilisearch.maxIndexingMemory | string | `"4Gb"` | Memory used by the indexing. Without it, Meilisearch takes two thirds of the node |
| meilisearch.maxIndexingThreads | int | `4` |  |
| meilisearch.persistence.size | string | `"100Gi"` |  |
| meilisearch.persistence.storageClass | string | `""` |  |
| meilisearch.resources.limits.memory | string | `"8Gi"` |  |
| meilisearch.resources.requests.cpu | string | `"250m"` |  |
| meilisearch.resources.requests.memory | string | `"1Gi"` |  |
| mispModules.allowedDomains | list | `[]` | Internet names that the modules may reach over HTTPS. Needs Cilium |
| mispModules.enabled | bool | `false` |  |
| mispModules.image.digest | string | `"sha256:4e10ba9b95ff3a9b3ae148ab76be45b375a1b30ef56fe3e0add03e07253cc86d"` |  |
| mispModules.image.repository | string | `"ghcr.io/misp/misp-docker/misp-modules"` |  |
| mispModules.image.tag | string | `"v3.1.10"` |  |
| mispModules.modules | list | `["dns","extract_url_components","hashlookup","ipasn","onion_lookup","pgp_keyserver","rdap","reversedns","vulnerability_lookup"]` | Modules offered to the analysts, the others are turned off. These ones need no account |
| mispModules.resources.limits.memory | string | `"2Gi"` |  |
| mispModules.resources.requests.cpu | string | `"50m"` |  |
| mispModules.resources.requests.memory | string | `"512Mi"` |  |
| nameOverride | string | `""` | Override the chart name in the labels |
| networkPolicy.allowedDomains | list | `[]` | Internet names that AIL may reach over HTTPS, see [Internet access](#internet-access). Needs Cilium |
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
| valkey.image.digest | string | `"sha256:082126f460d612af52b7266ca1b20e870a2f03487c680fabd1d6c053f6d2d6b1"` |  |
| valkey.image.repository | string | `"valkey/valkey"` |  |
| valkey.image.tag | string | `"8.1-alpine"` |  |
| valkey.resources.limits.memory | string | `"4Gi"` |  |
| valkey.resources.requests.cpu | string | `"250m"` |  |
| valkey.resources.requests.memory | string | `"512Mi"` |  |
| watch.enabled | bool | `false` |  |
| watch.existingConfigMap | string | `""` | ConfigMap with the key `watch.yaml`, managed outside of the chart. Wins over `list` |
| watch.list | object | `{}` | The list, see [Watch list](#watch-list) |
| watch.resources.limits.memory | string | `"1Gi"` |  |
| watch.resources.requests.cpu | string | `"50m"` |  |
| watch.resources.requests.memory | string | `"256Mi"` |  |
| web.resources.limits.memory | string | `"2Gi"` |  |
| web.resources.requests.cpu | string | `"250m"` |  |
| web.resources.requests.memory | string | `"512Mi"` |  |
| web.service.port | int | `7000` |  |
| web.service.type | string | `"ClusterIP"` |  |
| workers | object | see `values.yaml` | Containers running the modules. `run` takes groups (`importers`, `crawler`, `modules`, `images`, `trackers`, `sync`) or scripts. They share the pod of the web server, because they share its volume |
