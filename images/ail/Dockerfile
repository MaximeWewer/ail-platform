# syntax=docker/dockerfile:1

# AIL framework as a hardened, non-root, distroless image.
#
#   * No shell, package manager, pip, git or compiler in the final image.
#   * AIL is fetched at a pinned commit, then patches/ is applied. A patch that
#     no longer applies stops the build.
#   * Base images, Python packages and web assets are pinned by hash.
#
# Build:
#   docker build -f images/ail/Dockerfile -t ail-framework images

# Updated together by update.sh
ARG AIL_VERSION=v7.2
ARG AIL_COMMIT=0ca113e92381f2957ec188aaf607ce26f12b3cb1

# distroless only ships the Python of Debian: PYTHON_IMAGE also gives the one of
# the final image.
ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ARG RUNTIME_IMAGE=gcr.io/distroless/cc-debian13:nonroot@sha256:147226966a55b5d45e282d5c504872f2b0abcc2ef2a3a7eba44f8e175f872bdd

FROM ${RUNTIME_IMAGE} AS runtime-base


# AIL sources and their submodules, patched
FROM ${PYTHON_IMAGE} AS source

ARG AIL_COMMIT

RUN apt-get update && \
    apt-get install -y --no-install-recommends git ca-certificates

WORKDIR /opt/ail
RUN git init -q . && \
    git remote add origin https://github.com/ail-project/ail-framework.git && \
    git fetch -q --depth 1 origin "${AIL_COMMIT}" && \
    git checkout -q FETCH_HEAD && \
    git submodule update -q --init --depth 1

COPY ail/patches/ /patches/
RUN git apply --verbose /patches/*.patch && \
    find . -name .git -prune -exec rm -rf {} + && \
    rm -rf .github other_installers tests samples doc/screenshots logs temp var/www/submitted


# Python packages, checked against their hashes
FROM ${PYTHON_IMAGE} AS python-deps

ENV PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential pkg-config protobuf-compiler libprotobuf-dev \
        libssl-dev libmagic1t64 libzbar0t64 pgpdump tini

WORKDIR /build
COPY ail/requirements/requirements.lock ./
# The lock file is complete (--no-deps). Some packages are only published as
# sources: keep the compiled wheels.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --no-deps --require-hashes --target /opt/site-packages -r requirements.lock && \
    rm -rf /opt/site-packages/bin

# pyzbar looks for its library with ldconfig or gcc, which the image lacks.
RUN sed -i "s/find_library('zbar')/'libzbar.so.0'/" /opt/site-packages/pyzbar/zbar_library.py && \
    grep -q "'libzbar.so.0'" /opt/site-packages/pyzbar/zbar_library.py

# DomainClassifier downloads the list of the TLDs at its first start, and stops without it.
COPY ail/build/tlds /opt/site-packages/DomainClassifier/data/tlds
RUN sed -i 's|cachedir = os.path.join(userdir, ".DomainClassifier")|cachedir = os.path.join(os.path.dirname(__file__), "data")|' \
        /opt/site-packages/DomainClassifier/domainclassifier.py && \
    grep -q 'os.path.dirname(__file__), "data"' /opt/site-packages/DomainClassifier/domainclassifier.py

# OCR models, so that nothing is downloaded at run time. The default one, for
# the latin alphabet, chinese and japanese, is part of the package.
COPY ail/build/ocr_models.py /build/
RUN PYTHONPATH=/opt/site-packages python /build/ocr_models.py

# AIL starts a process for each regex: keep fork(), no longer the default.
RUN echo "import multiprocessing; multiprocessing.set_start_method('fork')" > /opt/site-packages/sitecustomize.py

COPY --from=runtime-base / /runtime-base
COPY common/*.sh /usr/local/bin/
RUN python_runtime.sh /rootfs && \
    collect_runtime_libs.sh /runtime-base /rootfs \
        /rootfs/usr/local \
        /opt/site-packages \
        /usr/bin/pgpdump \
        /usr/lib/x86_64-linux-gnu/libmagic.so.1 \
        /usr/lib/x86_64-linux-gnu/libzbar.so.0 && \
    mkdir -p /rootfs/usr/bin /rootfs/usr/lib/file && \
    cp /usr/bin/pgpdump /rootfs/usr/bin/ && \
    cp /usr/bin/tini-static /rootfs/usr/bin/tini && \
    cp -L /usr/lib/file/magic.mgc /rootfs/usr/lib/file/


# JavaScript and CSS libraries, checked against their hashes
FROM ${PYTHON_IMAGE} AS web-assets

RUN apt-get update && \
    apt-get install -y --no-install-recommends wget unzip git ca-certificates

WORKDIR /ail/var/www
COPY --from=source /opt/ail/var/www/update_thirdparty.sh ./
COPY ail/build/thirdparty.sha256 /tmp/
# The script ends with a pip upgrade that is of no use here.
RUN mkdir -p static/js static/css static/image && \
    sed -i '/^pip3 install/d' update_thirdparty.sh && \
    AIL_HOME=/ail bash ./update_thirdparty.sh && \
    sha256sum --quiet -c /tmp/thirdparty.sha256


# Application tree
FROM python-deps AS app

ARG AIL_VERSION

ENV AIL_HOME=/opt/ail \
    AIL_BIN=/opt/ail/bin \
    AIL_FLASK=/opt/ail/var/www \
    PYTHONPATH=/opt/site-packages

RUN apt-get install -y --no-install-recommends graphviz

WORKDIR /opt/ail
COPY --from=source /opt/ail ./
COPY ail/launcher.py ail/watch.py ail/forums.py ail/chats.py ./
COPY ail/build/docker_config.py /build/
COPY --from=web-assets /ail/var/www/static/ ./var/www/static/

# Files that AIL would otherwise write in its own tree when it starts.
RUN echo "${AIL_VERSION}" > update/current_version && \
    python /build/docker_config.py configs/core.cfg.sample configs/core.cfg.docker && \
    cp configs/core.cfg.docker configs/core.cfg && \
    mkdir -p doc var/www/static/json && \
    python -c "import sys; sys.path.append('bin'); from lib import ail_queues; ail_queues.save_queue_digraph()" && \
    rm configs/core.cfg && \
    ln -s /config/core.cfg configs/core.cfg && \
    ln -s /data/logs logs && \
    ln -s /data/temp temp && \
    ln -s /data/submitted var/www/submitted && \
    rm -r bin/trackers/yara/custom-rules && \
    ln -s /data/yara bin/trackers/yara/custom-rules && \
    mkdir /data-skel /config-skel && \
    find . -name '*.sh' -delete


FROM runtime-base

ARG AIL_VERSION
ARG AIL_COMMIT
ARG VERSION=dev

LABEL org.opencontainers.image.title="ail-framework" \
      org.opencontainers.image.description="AIL framework, hardened distroless image" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/MaximeWewer/ail-platform" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      io.github.ail-project.version="${AIL_VERSION}" \
      io.github.ail-project.commit="${AIL_COMMIT}"

ENV AIL_HOME=/opt/ail \
    AIL_BIN=/opt/ail/bin \
    AIL_FLASK=/opt/ail/var/www \
    AIL_COMMIT=${AIL_COMMIT} \
    PYTHONPATH=/opt/site-packages \
    PYTHONWARNINGS=ignore::SyntaxWarning \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MAGIC=/usr/lib/file/magic.mgc \
    TLDEXTRACT_DEFAULT_FETCH_TIMEOUT=2 \
    HOME=/tmp

COPY --from=python-deps --chown=0:0 /rootfs/ /
COPY --from=python-deps --chown=0:0 /opt/site-packages /opt/site-packages
COPY --from=app --chown=0:0 /opt/ail /opt/ail
# Named volumes inherit the owner of these directories.
COPY --from=app --chown=65532:65532 /data-skel /data
COPY --from=app --chown=65532:65532 /config-skel /config
COPY --from=app --chown=65532:65532 /config-skel /kvrocks-data

WORKDIR /opt/ail
# Numeric, for the runAsNonRoot check of Kubernetes.
USER 65532:65532
VOLUME ["/config", "/data"]
EXPOSE 7000

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/bin/python3", "/opt/ail/launcher.py"]
CMD ["run", "importers", "crawler", "modules", "images", "trackers"]
