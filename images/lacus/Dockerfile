# syntax=docker/dockerfile:1

# Lacus as two hardened, non-root, distroless images:
#   --target web      the API, without any browser
#   --target capture  the capture manager, with Chromium and Firefox
#
# Build:
#   docker build -f images/lacus/Dockerfile --target web -t lacus-web images
#   docker build -f images/lacus/Dockerfile --target capture -t lacus-capture images

ARG LACUS_VERSION=v1.29.0
ARG LACUS_COMMIT=6552fda5eb08887e123141cb4b45bc9641390c87

# distroless only ships the Python of Debian: PYTHON_IMAGE also gives the one of
# the final image.
ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
ARG RUNTIME_IMAGE=gcr.io/distroless/cc-debian13:nonroot@sha256:147226966a55b5d45e282d5c504872f2b0abcc2ef2a3a7eba44f8e175f872bdd

FROM ${RUNTIME_IMAGE} AS runtime-base


# Lacus sources
FROM ${PYTHON_IMAGE} AS source

ARG LACUS_COMMIT

RUN apt-get update && \
    apt-get install -y --no-install-recommends git ca-certificates

WORKDIR /src
RUN git init -q . && \
    git remote add origin https://github.com/ail-project/lacus.git && \
    git fetch -q --depth 1 origin "${LACUS_COMMIT}" && \
    git checkout -q FETCH_HEAD && \
    rm -rf .git

COPY lacus/build/global_proxy.py /build/
RUN python /build/global_proxy.py lacus/lacus.py


# Locked dependencies, checked against the hashes of poetry.lock
FROM ${PYTHON_IMAGE} AS python-deps

ARG POETRY_VERSION=2.2.1
ARG POETRY_EXPORT_VERSION=1.9.0

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/poetry && \
    /opt/poetry/bin/pip install \
        "poetry==${POETRY_VERSION}" \
        "poetry-plugin-export==${POETRY_EXPORT_VERSION}"

WORKDIR /build
COPY --from=source /src/pyproject.toml /src/poetry.lock /src/README.md /src/LICENSE ./
RUN /opt/poetry/bin/poetry export --only main -o requirements.txt && \
    pip install --require-hashes --only-binary :all: \
        --target /opt/site-packages -r requirements.txt

COPY lacus/build/browser_fallback.py /build/
RUN python /build/browser_fallback.py /opt/site-packages

COPY --from=source /src/bin/ ./bin/
COPY --from=source /src/lacus/ ./lacus/
RUN pip install --no-deps --target /opt/lacus-dist . && \
    cp -R /opt/lacus-dist/lacus-*.dist-info /opt/site-packages/ && \
    rm -rf /opt/site-packages/bin


# Application tree, shared by both images
FROM python-deps AS app

WORKDIR /app/lacus
COPY --from=source /src/bin/ ./bin/
COPY --from=source /src/lacus/ ./lacus/
COPY --from=source /src/website/ ./website/
COPY --from=source /src/config/ ./config/
COPY lacus/build/logging.json ./config/
COPY lacus/build/config.py /build/
# The cache directory holds the valkey socket: it is the only shared volume.
RUN python /build/config.py config/docker.generic.json.sample config/generic.json && \
    mkdir /cache-skel && \
    ln -s cache/secret_key secret_key


# Chromium, Firefox and the only system libraries they need
FROM python-deps AS browser

ENV PYTHONPATH=/opt/site-packages \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers

# libatomic1: needed by the Node.js binary bundled with Playwright.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libatomic1 tini fontconfig fonts-noto-core && \
    python -m playwright install --with-deps --no-shell chromium firefox

COPY --from=runtime-base / /runtime-base
COPY common/*.sh /usr/local/bin/

# The API only needs the libraries of the Python packages.
RUN python_runtime.sh /rootfs-web && \
    collect_runtime_libs.sh /runtime-base /rootfs-web /rootfs-web/usr/local /opt/site-packages

# NSS loads its modules with dlopen(), ldd does not list them.
RUN python_runtime.sh /rootfs && \
    collect_runtime_libs.sh /runtime-base /rootfs \
        /rootfs/usr/local \
        /opt/browsers \
        /opt/site-packages \
        /usr/lib/x86_64-linux-gnu/libsoftokn3.so \
        /usr/lib/x86_64-linux-gnu/libfreebl3.so \
        /usr/lib/x86_64-linux-gnu/libfreeblpriv3.so \
        /usr/lib/x86_64-linux-gnu/libnssckbi.so && \
    mkdir -p /rootfs/etc /rootfs/usr/share /rootfs/usr/bin && \
    cp -a /etc/fonts /rootfs/etc/ && \
    cp -a /usr/share/fonts /usr/share/fontconfig /rootfs/usr/share/ && \
    cp /usr/bin/tini-static /rootfs/usr/bin/tini


FROM runtime-base AS web

ARG LACUS_VERSION
ARG LACUS_COMMIT
ARG VERSION=dev

LABEL org.opencontainers.image.title="lacus-web" \
      org.opencontainers.image.description="Lacus API, hardened distroless image" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/MaximeWewer/ail-platform" \
      org.opencontainers.image.licenses="BSD-3-Clause" \
      io.github.ail-project.version="${LACUS_VERSION}" \
      io.github.ail-project.commit="${LACUS_COMMIT}"

ENV LACUS_HOME=/app/lacus \
    PYTHONPATH=/app/lacus:/opt/site-packages \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY --from=browser --chown=0:0 /rootfs-web/ /
COPY --from=python-deps --chown=0:0 /opt/site-packages /opt/site-packages
COPY --from=app --chown=0:0 /app/lacus /app/lacus
# A named volume inherits the owner of this directory.
COPY --from=app --chown=65532:65532 /cache-skel /app/lacus/cache

WORKDIR /app/lacus/website
# Numeric, for the runAsNonRoot check of Kubernetes.
USER 65532:65532
EXPOSE 7100

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/usr/bin/python3", "-c", "import urllib.request as r; assert r.urlopen('http://127.0.0.1:7100/redis_up', timeout=4).read().strip() == b'true'"]

ENTRYPOINT ["/usr/bin/python3", "-m", "gunicorn"]
CMD ["--bind", "0.0.0.0:7100", \
     "--workers", "4", \
     "--worker-tmp-dir", "/dev/shm", \
     "--graceful-timeout", "2", \
     "--timeout", "300", \
     "--max-requests", "2000", \
     "--max-requests-jitter", "100", \
     "web:app"]


FROM runtime-base AS capture

ARG LACUS_VERSION
ARG LACUS_COMMIT
ARG VERSION=dev

LABEL org.opencontainers.image.title="lacus-capture" \
      org.opencontainers.image.description="Lacus capture manager with Chromium and Firefox, hardened distroless image" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/MaximeWewer/ail-platform" \
      org.opencontainers.image.licenses="BSD-3-Clause" \
      io.github.ail-project.version="${LACUS_VERSION}" \
      io.github.ail-project.commit="${LACUS_COMMIT}"

ENV LACUS_HOME=/app/lacus \
    PYTHONPATH=/app/lacus:/opt/site-packages \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    HOME=/tmp

COPY --from=browser --chown=0:0 /rootfs/ /
COPY --from=browser --chown=0:0 /opt/browsers /opt/browsers
COPY --from=python-deps --chown=0:0 /opt/site-packages /opt/site-packages
COPY --from=app --chown=0:0 /app/lacus /app/lacus
# A named volume inherits the owner of this directory.
COPY --from=app --chown=65532:65532 /cache-skel /app/lacus/cache

WORKDIR /app/lacus
# Numeric, for the runAsNonRoot check of Kubernetes.
USER 65532:65532

# Browsers leave orphan processes behind: tini reaps them.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/bin/python3", "-m", "bin.capture_manager"]
