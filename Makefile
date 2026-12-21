#   make docs         - regenerate the chart READMEs (needs helm-docs).
#   make docs-check   - fail if a README is stale.
#   make lint         - helm lint, defaults and every ci/*-values.yaml.
#   make template     - render every ci/*-values.yaml and check the manifests.
#   make kubeconform  - validate the rendered manifests against the schemas.
#   make lint-images  - hadolint and compose syntax.
#   make images       - build the five images, tagged ail-platform/<name>:test.
#   make test         - start the whole stack on these images and test it.
#   make test-nodriver - read local pages with the nodriver image.
#   make test-sync    - synchronise two AIL servers.
#   make test-kind    - install the charts in a temporary kind cluster and test them.

CHARTS       := ail lacus
KUBE_VERSION ?= 1.34.0
HADOLINT     := docker run --rm -i hadolint/hadolint hadolint --ignore DL3008 --ignore DL3009 --ignore DL3059 -

.PHONY: docs docs-check lint template kubeconform lint-images images test test-nodriver test-sync test-kind

docs:
	helm-docs --chart-search-root=charts --skip-version-footer

docs-check:
	@tmp=$$(mktemp -d) && cp -R charts $$tmp/ && \
	  helm-docs --chart-search-root=$$tmp/charts --skip-version-footer >/dev/null && \
	  for c in $(CHARTS); do \
	    diff -q charts/$$c/README.md $$tmp/charts/$$c/README.md || \
	      { echo "ERROR: README of $$c out of date - run 'make docs'"; exit 1; }; \
	  done
	@echo 'READMEs up to date.'

lint:
	@for c in $(CHARTS); do for f in charts/$$c/ci/*-values.yaml; do \
	  helm lint charts/$$c -f $$f >/dev/null || { helm lint charts/$$c -f $$f; exit 1; }; \
	done; done
	@echo 'Lint ok for every ci/*-values.yaml.'

template:
	@for c in $(CHARTS); do python3 scripts/check-manifests.py charts/$$c || exit 1; done

# The CRDs come from the datree catalog; anything else unknown is an error.
kubeconform:
	@for c in $(CHARTS); do for f in charts/$$c/ci/*-values.yaml; do \
	  echo "== $$f"; \
	  helm template ci charts/$$c -f $$f --kube-version $(KUBE_VERSION) | \
	    docker run --rm -i ghcr.io/yannh/kubeconform:v0.6.7 -strict -summary \
	      -kubernetes-version $(KUBE_VERSION) \
	      -schema-location default \
	      -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
	      - || exit 1; \
	done; done

lint-images:
	@for i in ail lacus nodriver tor; do echo "== $$i"; $(HADOLINT) < images/$$i/Dockerfile || exit 1; done
	docker compose config -q

images:
	docker build -f images/ail/Dockerfile -t ail-platform/ail-framework:test images
	docker build -f images/lacus/Dockerfile --target web -t ail-platform/lacus-web:test images
	docker build -f images/lacus/Dockerfile --target capture -t ail-platform/lacus-capture:test images
	docker build -f images/tor/Dockerfile -t ail-platform/tor:test images
	docker build -f images/nodriver/Dockerfile -t ail-platform/nodriver:test images

test test-sync test-kind: export AIL_IMAGE = ail-platform/ail-framework:test
test test-sync test-kind: export LACUS_WEB_IMAGE = ail-platform/lacus-web:test
test test-sync test-kind: export LACUS_CAPTURE_IMAGE = ail-platform/lacus-capture:test
test test-sync test-kind: export TOR_IMAGE = ail-platform/tor:test
test-kind: export NODRIVER_IMAGE = ail-platform/nodriver:test

test:
	tests/run.sh --tor

test-nodriver:
	tests/nodriver.sh

test-sync:
	tests/sync.sh

test-kind:
	tests/kind.sh --tor
