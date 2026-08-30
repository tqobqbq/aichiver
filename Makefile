.PHONY: test test-integration productize migrate bootstrap readiness ai-status ai-smoke gate secret local-db-status local-install local-migrate local-bootstrap local-setup local-readiness local-schema-drift-check local-reset-schema local-print-config local-ai-status local-gate local-topic-summary local-run-topic local-serve archive-url replay-capture frontend-build frontend-dev frontend-test

# Helper: source local .env.local before running a aichiver subcommand.
# Usage:  make archive-url URL='http://example.com'
#         make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html
LOCAL_ENV_SOURCE = set -a; if [ -f .env.local ]; then . ./.env.local || exit $$?; fi; set +a;
FRONTEND_INSTALL_STAMP = frontend/node_modules/.aichiver-install-stamp

test:
	env -u AICHIVER_CODEX_PROVIDER_ID python3 -m pytest

test-integration:
	@$(LOCAL_ENV_SOURCE) if [ -z "$$AICHIVER_TEST_POSTGRES_URL" ]; then echo 'AICHIVER_TEST_POSTGRES_URL is required'; exit 2; fi; env -u AICHIVER_CODEX_PROVIDER_ID python3 -m pytest -m integration

productize: test local-readiness local-gate

migrate:
	alembic upgrade head

bootstrap:
	python3 -m aichiver.main bootstrap

readiness:
	python3 -m aichiver.main readiness-snapshot

ai-status:
	python3 -m aichiver.main ai-provider-status

ai-smoke:
	python3 -m aichiver.main ai-provider-smoke

gate:
	python3 -m aichiver.main productization-gate

secret:
	python3 -m aichiver.main generate-secret-key

local-db-status:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main database-status

local-install:
	python3 -m pip install -e .[dev]

local-migrate:
	@$(LOCAL_ENV_SOURCE) alembic upgrade head

local-bootstrap:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main bootstrap

local-setup: local-db-status local-migrate local-bootstrap

local-readiness:
	@$(LOCAL_ENV_SOURCE) AICHIVER_LOCAL_READINESS_MODE=true python3 -m aichiver.main readiness-snapshot

local-schema-drift-check:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main schema-drift-check

local-reset-schema:
	@if [ "$(I_UNDERSTAND_DATA_LOSS)" != "true" ]; then echo 'usage: make local-reset-schema I_UNDERSTAND_DATA_LOSS=true [BOOTSTRAP=true]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main reset-local-schema --i-understand-data-loss $(if $(BOOTSTRAP),--bootstrap,)

local-print-config:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main print-config

local-ai-status:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main ai-provider-status

local-gate:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main productization-gate

local-topic-summary:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main topic-summary

local-run-topic:
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main run-topic $(ARGS)

local-serve:
	@$(LOCAL_ENV_SOURCE) AICHIVER_LOCAL_READINESS_MODE=true python3 -m aichiver.main serve

archive-url:
	@if [ -z "$(URL)" ]; then echo 'usage: make archive-url URL="http://example.com" [SAVE_RENDER=.artifacts/x.html]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m aichiver.main archive-url "$(URL)" $(if $(SAVE_RENDER),--save-render "$(SAVE_RENDER)",)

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
