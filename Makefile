.PHONY: ensure-venv install run demo test scrape-wiki import-mapping test-matcher test-reddit reddit-token build-docker stop-docker run-docker docker help

VENV ?= .venv
PYTHON ?= python3
PIP := $(VENV)/bin/pip
PY := $(VENV)/bin/python
PIP_INSTALL_FLAGS ?= --no-cache-dir --only-binary=:all:

DOCKER_BIN ?= docker
DOCKER ?= $(shell \
	if command -v "$(DOCKER_BIN)" >/dev/null 2>&1; then \
		if "$(DOCKER_BIN)" ps >/dev/null 2>&1; then \
			printf '%s' "$(DOCKER_BIN)"; \
		elif command -v sudo >/dev/null 2>&1 && sudo -n "$(DOCKER_BIN)" ps >/dev/null 2>&1; then \
			printf '%s' "sudo -n $(DOCKER_BIN)"; \
		else \
			printf '%s' "$(DOCKER_BIN)"; \
		fi; \
	else \
		printf '%s' "$(DOCKER_BIN)"; \
	fi)
IMAGE ?= reddit-wiki-linker
TAG ?= latest
CONTAINER ?= reddit-wiki-linker

help:
	@echo "make install        - create venv and install deps"
	@echo "make run            - run the bot with .env"
	@echo "make demo           - run in demo mode (logs replies, does not post)"
	@echo "make test           - run unit tests"
	@echo "make test-reddit    - validate Reddit auth and fetch live comments"
	@echo "make reddit-token   - obtain Reddit refresh token (OAuth flow)"
	@echo "make scrape-wiki    - scrape poewiki shorthand page to data/scraped_terms.json"
	@echo "make import-mapping - import data/scraped_terms.json into SQLite"
	@echo "make test-matcher   - interactive matcher CLI (type bracket queries)"
	@echo "make build-docker   - build Docker image ($(IMAGE):$(TAG))"
	@echo "make stop-docker    - stop and remove container ($(CONTAINER))"
	@echo "make run-docker     - (re)build image then run named container in foreground"
	@echo "make docker         - build-docker + run-docker"

ensure-venv:
	@test -x "$(PY)" || ($(PYTHON) -m venv "$(VENV)" && "$(PIP)" install --upgrade pip)

install: ensure-venv
	"$(PIP)" install $(PIP_INSTALL_FLAGS) -r requirements.txt

ensure-data:
	@mkdir -p data

ensure-env:
	@test -f "$(CURDIR)/.env" || (cp "$(CURDIR)/.env.example" "$(CURDIR)/.env" && \
		printf '%s\n' "Created .env from .env.example — fill it in, then re-run." && \
		exit 1)

run: install ensure-env ensure-data
	"$(PY)" -m reddit_wiki_linker

demo: install ensure-env ensure-data
	DEMO_MODE=true DB_PATH=data/reddit_wiki_linker_demo.sqlite3 "$(PY)" -m reddit_wiki_linker

test: install
	"$(PY)" -m pytest tests/ -v

test-reddit: install ensure-env
	"$(PY)" -m tools.test_reddit_auth

reddit-token: install ensure-env
	"$(PY)" -m tools.obtain_refresh_token

scrape-wiki: install ensure-env ensure-data
	"$(PY)" -m tools.scrape_wiki

import-mapping: install ensure-env ensure-data
	"$(PY)" -m tools.import_mapping

test-matcher: install ensure-data
	"$(PY)" -m tools.test_matcher

build-docker: ensure-data
	$(DOCKER) build -t "$(IMAGE):$(TAG)" "$(CURDIR)"

stop-docker:
	@if $(DOCKER) container inspect "$(CONTAINER)" >/dev/null 2>&1; then \
		if [ "$$($(DOCKER) inspect -f '{{.State.Running}}' "$(CONTAINER)" 2>/dev/null)" = "true" ]; then \
			echo "Stopping container $(CONTAINER)"; \
			$(DOCKER) stop "$(CONTAINER)" >/dev/null; \
		fi; \
		echo "Removing container $(CONTAINER)"; \
		$(DOCKER) rm "$(CONTAINER)" >/dev/null; \
	else \
		echo "Container $(CONTAINER) not found; nothing to stop."; \
	fi

run-docker: ensure-env ensure-data stop-docker
	@config_mount=""; \
	if [ -f "$(CURDIR)/multi_server_config.json" ]; then \
		config_mount="-v $(CURDIR)/multi_server_config.json:/app/multi_server_config.json:ro"; \
	fi; \
	$(DOCKER) run --rm \
		--name "$(CONTAINER)" \
		--env-file "$(CURDIR)/.env" \
		-v "$(CURDIR)/data:/app/data" \
		$$config_mount \
		--read-only \
		--tmpfs /tmp:rw,noexec,nosuid,nodev \
		--cap-drop ALL \
		--security-opt no-new-privileges \
		--pids-limit 256 \
		--memory 512m \
		--cpus 1.0 \
		--user "$$(id -u):$$(id -g)" \
		"$(IMAGE):$(TAG)"

docker: build-docker run-docker
