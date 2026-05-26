.PHONY: test productize postgres-up app-up compose-config migrate bootstrap readiness ai-status ai-smoke gate secret local-db-status local-install local-migrate local-bootstrap local-setup local-readiness local-print-config local-ai-status local-gate local-topic-summary local-run-topic local-frontier-worker local-search-indexer local-serve archive-url replay-capture

# Helper: source local .env.local before running a webarchiver subcommand.
# Usage:  make archive-url URL='http://example.com'
#         make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html
LOCAL_ENV_SOURCE = set -a && [ -f .env.local ] && . ./.env.local; set +a;

test:
	env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q

productize: test local-readiness local-gate

postgres-up:
	docker compose up -d postgres

app-up:
	docker compose up --build app

compose-config:
	docker compose config

migrate:
	alembic upgrade head

bootstrap:
	python3 -m webarchiver.main bootstrap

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

local-setup: local-db-status local-migrate local-bootstrap

local-readiness:
	@$(LOCAL_ENV_SOURCE) WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main readiness-snapshot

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

local-frontier-worker:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main frontier-worker-daemon --worker-id "$${WEBARCHIVER_FRONTIER_WORKER_ID:-worker-local-0}" --shard-id "$${WEBARCHIVER_FRONTIER_WORKER_SHARD_ID:-0}" $(ARGS)

local-search-indexer:
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main search-indexer-daemon --worker-id "$${WEBARCHIVER_SEARCH_INDEXER_WORKER_ID:-search-indexer-local-0}" $(ARGS)

local-serve:
	@$(LOCAL_ENV_SOURCE) WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main serve

archive-url:
	@if [ -z "$(URL)" ]; then echo 'usage: make archive-url URL="http://example.com" [SAVE_RENDER=.artifacts/x.html]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main archive-url "$(URL)" $(if $(SAVE_RENDER),--save-render "$(SAVE_RENDER)",)

replay-capture:
	@if [ -z "$(ID)" ]; then echo 'usage: make replay-capture ID=12 [KIND=get] [OUTPUT=.artifacts/cap.html]'; exit 2; fi
	@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main replay-capture --kind "$(or $(KIND),get)" --id "$(ID)" $(if $(OUTPUT),--output "$(OUTPUT)",)
