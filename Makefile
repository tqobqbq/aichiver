.PHONY: test test-integration productize migrate bootstrap provision-site-ai-role readiness ai-status ai-smoke gate secret local-db-status local-install local-migrate local-bootstrap local-provision-site-ai-role local-setup local-readiness local-schema-drift-check local-reset-schema local-print-config local-ai-status local-gate local-topic-summary local-run-topic local-serve archive-url replay-capture frontend-install frontend-build frontend-dev frontend-test

# Helper: source local .env.local before running a webarchiver subcommand.
# Usage:  make archive-url URL='http://example.com'
#         make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html
LOCAL_ENV_SOURCE = set -a && [ -f .env.local ] && . ./.env.local; set +a;

test:
	env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q

test-integration:
	@$(LOCAL_ENV_SOURCE) env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q -m integration

productize: test local-readiness local-gate

migrate:
	alembic upgrade head

bootstrap:
	python3 -m webarchiver.main bootstrap

provision-site-ai-role:
	python3 -m webarchiver.main provision-site-ai-role

readiness:
	python3 -m webarchiver.main readiness-snapshot

ai-status:
	python3 -m webarchiver.main ai-provider-status

ai-smoke:
	python3 -m webarchiver.main ai-provider-smoke

gate:
	python3 -m webarchiver.main productization-gate

secret:
	python3 -m webarchiver.main generate-secret-key

local-db-status:
	pg_isready -h localhost -p 5432 -U webarchiver -d webarchiver

local-install:
	python3 -m pip install -e .[dev]

local-migrate:
	@$(LOCAL_ENV_SOURCE) alembic upgrade head

local-bootstrap:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main bootstrap

local-provision-site-ai-role:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main provision-site-ai-role

local-setup: local-db-status local-migrate local-bootstrap

local-readiness:
	@$(LOCAL_ENV_SOURCE) WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main readiness-snapshot

local-schema-drift-check:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main schema-drift-check

local-reset-schema:
	@if [ "$(I_UNDERSTAND_DATA_LOSS)" != "true" ]; then echo 'usage: make local-reset-schema I_UNDERSTAND_DATA_LOSS=true [BOOTSTRAP=true]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main reset-local-schema --i-understand-data-loss $(if $(BOOTSTRAP),--bootstrap,)

local-print-config:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main print-config

local-ai-status:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main ai-provider-status

local-gate:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main productization-gate

local-topic-summary:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main topic-summary

local-run-topic:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main run-topic $(ARGS)

local-serve:
	@$(LOCAL_ENV_SOURCE) WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main serve

archive-url:
	@if [ -z "$(URL)" ]; then echo 'usage: make archive-url URL="http://example.com" [SAVE_RENDER=.artifacts/x.html]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main archive-url "$(URL)" $(if $(SAVE_RENDER),--save-render "$(SAVE_RENDER)",)

replay-capture:
	@if [ -z "$(ID)" ]; then echo 'usage: make replay-capture ID=12 [KIND=get] [OUTPUT=.artifacts/cap.html]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main replay-capture --kind "$(or $(KIND),get)" --id "$(ID)" $(if $(OUTPUT),--output "$(OUTPUT)",)

# Frontend targets (not wired into make test; run manually when developing the console UI)
frontend-install:
	cd frontend && npm install

frontend-build: frontend-install
	cd frontend && npm run build

frontend-dev: frontend-install
	cd frontend && npm run dev

frontend-test: frontend-install
	cd frontend && npm run test
