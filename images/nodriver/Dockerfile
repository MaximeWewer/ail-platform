# syntax=docker/dockerfile:1

# nodriver and Chromium, for the pages that check the browser before they answer.
# Not distroless: the X server needs a shell and xkbcomp. Non-root, read-only.
#
# Build:
#   docker build -f images/nodriver/Dockerfile -t nodriver images

ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

FROM ${PYTHON_IMAGE}

ARG VERSION=dev

LABEL org.opencontainers.image.title="nodriver" \
      org.opencontainers.image.description="nodriver and Chromium in a virtual screen, non-root image" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/MaximeWewer/ail-platform" \
      org.opencontainers.image.licenses="BSD-3-Clause AND AGPL-3.0-only"

ENV BROWSER=/usr/bin/chromium \
    HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Debian publishes the security updates of Chromium: rebuild to get them.
RUN apt-get update && \
    apt-get install -y --no-install-recommends chromium xvfb tini fonts-noto-core && \
    rm -rf /var/lib/apt/lists/* && \
    find / -xdev -perm /6000 -type f -exec chmod a-s {} +

COPY nodriver/requirements.txt /tmp/
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --only-binary :all: \
        -r /tmp/requirements.txt && \
    pip uninstall -y pip && \
    rm /tmp/requirements.txt

COPY --chmod=755 nodriver/capture.py /usr/local/bin/capture

WORKDIR /tmp
USER 65532:65532

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/capture"]
