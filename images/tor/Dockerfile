# syntax=docker/dockerfile:1

# Tor client, as a SOCKS5 proxy for Lacus: non-root, distroless.
#
# Build:
#   docker build -f images/tor/Dockerfile -t tor images

ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ARG RUNTIME_IMAGE=gcr.io/distroless/base-debian13:nonroot@sha256:90ec1ffea069bc956aefca8e868eaf22db7126950e25fc63913c07a5c518ec75

FROM ${RUNTIME_IMAGE} AS runtime-base


FROM ${PYTHON_IMAGE} AS tor

# Debian publishes the security updates of Tor: rebuild to get them.
RUN apt-get update && \
    apt-get install -y --no-install-recommends tor

COPY --from=runtime-base / /runtime-base
COPY common/collect_runtime_libs.sh /usr/local/bin/
RUN collect_runtime_libs.sh /runtime-base /rootfs /usr/bin/tor && \
    mkdir -p /rootfs/usr/bin /rootfs/var/lib/dpkg/status.d /data-skel && \
    cp /usr/bin/tor /rootfs/usr/bin/ && \
    dpkg-query -s tor > /rootfs/var/lib/dpkg/status.d/tor


FROM runtime-base

ARG VERSION=dev

LABEL org.opencontainers.image.title="tor" \
      org.opencontainers.image.description="Tor client, hardened distroless image" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/MaximeWewer/ail-platform" \
      org.opencontainers.image.licenses="BSD-3-Clause"

COPY --from=tor --chown=0:0 /rootfs/ /
COPY --from=tor --chown=65532:65532 --chmod=700 /data-skel /data
COPY tor/torrc /etc/tor/torrc

USER 65532:65532
VOLUME ["/data"]
EXPOSE 9050

ENTRYPOINT ["/usr/bin/tor", "-f", "/etc/tor/torrc"]
