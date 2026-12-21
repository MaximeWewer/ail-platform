# ail-platform

Hardened container images and Helm charts for the [AIL framework](https://github.com/ail-project/ail-framework), which collects and analyses leaks, and [Lacus](https://github.com/ail-project/lacus), its crawler.

- **Distroless and non-root**: no shell, package manager, pip or compiler in the images. Only `nodriver` keeps a Debian base, for its X server.
- No Linux capability, works with a read-only root filesystem.
- Sources, Python packages, web assets and base images are pinned by hash.
- No default password.
- The crawler reaches Internet through Tor only.
- The crawler can run in a [gVisor](charts/lacus/README.md#gvisor) sandbox, and is tested this way.

This is not an official project of AIL.

| Image | Content |
| --- | --- |
| `ghcr.io/maximewewer/ail-framework` | AIL: web server and modules |
| `ghcr.io/maximewewer/lacus-web` | Lacus: API |
| `ghcr.io/maximewewer/lacus-capture` | Lacus: capture manager, with Chromium and Firefox |
| `ghcr.io/maximewewer/tor` | Tor client |
| `ghcr.io/maximewewer/nodriver` | [nodriver](https://github.com/ultrafunkamsterdam/nodriver) (AGPL-3.0) and Chromium in a virtual screen: reads the pages that check the browser first. The proxy, or its absence, is always explicit |

They are released together, under the same version. amd64 only.

## Kubernetes

| Chart | Documentation |
| --- | --- |
| `oci://ghcr.io/maximewewer/charts/lacus` | [charts/lacus](charts/lacus/README.md) |
| `oci://ghcr.io/maximewewer/charts/ail` | [charts/ail](charts/ail/README.md) |

Two charts, because the crawler belongs on a node of its own, with its own network rules.

## Docker Compose

```bash
docker compose up -d

# Password of admin@admin.test: change it, then delete this file
docker compose exec web /usr/bin/python3 -c "print(open('/data/DEFAULT_PASSWORD').read())"
```

The web interface listens on <http://127.0.0.1:7000>, in plain HTTP: put a TLS reverse proxy in front of it to expose it. With every module started, AIL needs about 7 GB of memory before any data.

## AIL image

There is no shell: everything goes through `launcher.py`, which replaces `LAUNCH.sh` and `screen`. It starts the modules, restarts those that stop and forwards signals.

| Command | Effect |
| --- | --- |
| `gen-config <directory>` | Writes `core.cfg` and `kvrocks.conf`. Its variables are listed in `launcher.py` |
| `init` | Waits for the databases, updates them, creates the first admin |
| `watch [--once\|--check] <file>` | Keeps AIL in line with a list of trackers and sources, see [the chart](charts/ail/README.md#watch-list) |
| `run <group or script>...` | Runs modules. Groups: `importers`, `crawler`, `modules`, `images`, `trackers`, `sync` |

`/config` holds the configuration and can be read-only. `/data` holds everything that AIL writes.

AIL is fetched at a pinned commit, then [`patches/`](images/ail/patches) is applied:

| Patch | Why |
| --- | --- |
| `0001-run-without-git` | AIL calls git to display its version |
| `0002-pgpdump-without-echo` | `PgpDump` pipes the `echo` command |
| `0003-translation-without-server` | `Translation` crashes when no LibreTranslate server is set |
| `0004-ocr-with-rapidocr` | Text in images: RapidOCR instead of EasyOCR, which needs PyTorch |
| `0005-qreader-optional` | QR codes: the last fallback needs PyTorch, the two others stay |
| `0006-sync-without-screen` | Synchronisation between AIL servers: processes instead of `screen` |
| `0007-sync-repair-and-tls` | Same: works with current `websockets` and `redis` libraries, and **checks the TLS certificate** of the remote server |
| `0008-api-tracker-matches` | `GET /api/v1/trackers/matches` lists the alerts, without their content. A `read_only` user can only call it and `0014` |
| `0009-jwt-login` | Single sign-on with the JWT of a reverse proxy, such as Teleport |
| `0010-taxonomies-without-internet` | Every page that shows a tagged object downloads a list from GitHub: without Internet access, it hangs then fails. The local copy is used |
| `0011-passive-ssh-timeout` | The crawler asks a Passive SSH server about each site, without a time limit: two minutes lost per site when it cannot be reached |
| `0013-track-forum-posts` | The trackers never look at the posts of the forums |
| `0014-api-forum-announcements` | `GET /api/v1/forums/announcements` lists the first post of the new threads, with the personal data masked: who claims to have leaked what |
| `0015-crawler-deleted-schedule` | A schedule deleted while the crawler works on it stops the crawler, or stays in the queue and blocks the next ones |
| `0016-search-new-chat-protocol` | The search refuses the chats of a protocol that was not there when the interface started: `Unknow index: ctelegram` |

Differences with a standard AIL:

- The list of the TLDs is in the image: without it, `Hosts` and `DomClassifier` never start offline.
- The OCR models are in the image: latin alphabet, Chinese, Japanese, Cyrillic, Arabic, Korean, Devanagari and Thai. `AIL_OCR_THREADS` sets the threads, 2 by default.
- Domains found in leaks are resolved by the DNS of the container, not by `8.8.8.8`. `AIL_DNS` changes it.
- Single sign-on is off unless `AIL_JWT_JWKS_URL`, `AIL_JWT_ISSUER`, `AIL_JWT_AUDIENCE` and `AIL_JWT_ROLES` (`ail-admins=admin,analysts=user`) are set on the web server. Accounts are created at the first login and their role follows the token at each request. A local account is never opened this way, and the REST API keeps its own keys.
- Synchronisation is off unless the `sync` group runs. AIL only synchronises items, once every module is done with them: keep the `modules` and `trackers` groups running. `AIL_SYNC_CERT_DIR` holds `server.crt` and `server.key`, `AIL_SYNC_CA_FILE` the certificates of the remote servers.

## Development

```bash
make images test          # build, start everything, send a fake leak, capture pages through Tor
make test-sync            # synchronise two AIL servers
make test-kind            # install the charts in a temporary kind cluster, Lacus under gVisor
make lint template kubeconform lint-images docs
images/ail/update.sh master   # move to a newer AIL: checks the patches, regenerates the lock file
images/lacus/update.sh        # move to the last release of Lacus
```

If the build then reports a mismatch in `images/ail/build/thirdparty.sha256`, a web asset changed upstream: check it before updating the file.

Two workflows, both started by hand: `release images`, then `release charts`, which releases both charts by default. The `appVersion` of a chart is the version of the images.

## Verify

```bash
gh attestation verify oci://ghcr.io/maximewewer/ail-framework:latest --repo MaximeWewer/ail-platform
```

## Licence

The files of this repository are under the licence in [`LICENSE`](LICENSE). AIL, and therefore its patches and its image, are under AGPL-3.0. Lacus and Tor are under BSD-3-Clause.
