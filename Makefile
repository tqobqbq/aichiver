.PHONY: test test-integration productize local-install local-bootstrap local-readiness local-reset-schema local-print-config local-gate local-topic-summary local-run-topic local-serve archive-url replay-capture frontend-install frontend-build frontend-dev frontend-test

# Helper: source local .env.local before running a aichiver subcommand.
# Usage:  make archive-url URL='http://example.com'
#         make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html
LOCAL_ENV_SOURCE = set -a; if [ -f .env.local ]; then . ./.env.local || exit $$?; fi; set +a;
FRONTEND_INSTALL_STAMP = frontend/node_modules/.aichiver-install-stamp

test:
	python3 -m pytest

test-integration: export AICHIVER_TEST_POSTGRES_URL ?= $(shell python3 -c \
	'from dotenv import dotenv_values; print(dotenv_values(".env.local").get("AICHIVER_TEST_POSTGRES_URL") or "")')
test-integration:
	@: "$${AICHIVER_TEST_POSTGRES_URL:?AICHIVER_TEST_POSTGRES_URL is required}"
	python3 -m pytest -m integration

productize: test local-readiness local-gate

local-install:
	python3 -m pip install -e ../aisolver -e ../migagent -e ".[dev]"

local-bootstrap:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main bootstrap

local-readiness:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main readiness-snapshot

local-reset-schema:
	@if [ "$(I_UNDERSTAND_DATA_LOSS)" != "true" ]; then echo 'usage: make local-reset-schema I_UNDERSTAND_DATA_LOSS=true [BOOTSTRAP=true]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main reset-local-schema --i-understand-data-loss $(if $(BOOTSTRAP),--bootstrap,)

local-print-config:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main print-config

local-gate:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main productization-gate

local-topic-summary:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main topic-summary

local-run-topic:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main run-topic $(ARGS)

local-serve:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main serve

archive-url:
	@if [ -z "$(URL)" ]; then echo 'usage: make archive-url URL="http://example.com"'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main archive-url "$(URL)"

replay-capture:
	@if [ -z "$(ID)" ]; then echo 'usage: make replay-capture ID=12 [KIND=get] [OUTPUT=.artifacts/cap.html]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main replay-capture --kind "$(or $(KIND),get)" --id "$(ID)" $(if $(OUTPUT),--output "$(OUTPUT)",)

# Frontend targets (not wired into make test; run manually when developing the console UI)
frontend-install: $(FRONTEND_INSTALL_STAMP)

$(FRONTEND_INSTALL_STAMP): frontend/package.json frontend/package-lock.json
	cd frontend && npm ci
	touch $@

frontend-build: frontend-install
	cd frontend && npm run build

frontend-dev: frontend-install
	cd frontend && npm run dev

frontend-test: frontend-install
	cd frontend && npm run test
