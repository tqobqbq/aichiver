.PHONY: test productize postgres-up app-up compose-config migrate bootstrap readiness ai-status ai-smoke gate secret local-db-status local-install local-setup local-readiness local-serve

test:
	env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q

productize: test compose-config gate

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

local-setup: local-db-status migrate bootstrap

local-readiness:
	WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main readiness-snapshot

local-serve:
	WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main serve
