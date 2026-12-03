# Shortcuts for the common paths. `make help` lists them. Every target is a thin wrapper around a command
# documented in README.md, so nothing here is required: copy the command if you'd rather not use make.
SHELL := /bin/bash
VENV ?= .venv
PY := $(VENV)/bin/python
KUBESAGE := $(VENV)/bin/kubesage
VM ?= http://localhost:8428
HELM ?= helm
IMAGE ?= kubesage:dev
CHART := charts/kubesage

.DEFAULT_GOAL := help
.PHONY: help install up down demo serve doctor test e2e browser lint-chart image clean

help: ## list the targets
	@grep -hE '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

$(KUBESAGE):
	python3 -m venv $(VENV) && $(VENV)/bin/pip install -q -e '.[dev]'

install: $(KUBESAGE) ## create .venv and install KubeSage with the test tools

up: ## start VictoriaMetrics, Grafana, vmalert and Alertmanager (docker compose)
	docker compose up -d

down: ## stop the compose stack (data volumes are kept)
	docker compose down

demo: install up ## simulate 30 days of a small shop, then costs and a right-sizing run (mock mode, no API key)
	@for _ in $$(seq 60); do curl -fs $(VM)/health >/dev/null && break; sleep 1; done
	$(KUBESAGE) simulate --vm $(VM)
	$(KUBESAGE) costs --vm $(VM)
	$(KUBESAGE) analyze --vm $(VM)

serve: install ## the Control Center on http://127.0.0.1:8600 (generates an API token if none is set)
	@KUBESAGE_API_TOKEN=$${KUBESAGE_API_TOKEN:-$$(openssl rand -hex 24)}; \
	 echo "API token: $$KUBESAGE_API_TOKEN"; KUBESAGE_API_TOKEN=$$KUBESAGE_API_TOKEN $(KUBESAGE) serve --vm $(VM)

doctor: install ## check config, metrics, cluster and tools
	$(KUBESAGE) doctor --vm $(VM)

test: install ## unit tests (chart tests too when helm is on PATH)
	PATH="$$PWD/.bin:$$PATH" $(PY) -m pytest -q

e2e: install ## end-to-end against the database at VM=...
	scripts/ci-e2e.sh $(VM)

browser: install ## browser checks (needs: pip install playwright && playwright install chromium)
	$(PY) tests/browser_smoke.py --output-dir browser-results

lint-chart: ## helm lint + render every CI value set
	@for f in $(CHART)/ci/*.yaml; do $(HELM) lint $(CHART) -f $$f >/dev/null && \
	  $(HELM) template kubesage $(CHART) -f $$f >/dev/null && echo "ok $$f" || exit 1; done

image: ## build the container image as IMAGE=kubesage:dev
	docker build --build-arg VERSION=$$($(PY) -c 'import kubesage; print(kubesage.__version__)') -t $(IMAGE) .

clean: ## remove analysis runs and caches (not .venv, not docker volumes)
	rm -rf out browser-results .pytest_cache
	find . -name __pycache__ -type d -prune -not -path './$(VENV)/*' -exec rm -rf {} +
