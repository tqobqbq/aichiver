from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_docker_compose_defines_postgres_service_for_default_database_url() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "app:" in compose
    assert "build:" in compose
    assert "depends_on:" in compose
    assert "postgres:" in compose
    assert "condition: service_healthy" in compose
    assert "WEBARCHIVER_DATABASE_URL: postgresql+psycopg://webarchiver:webarchiver@postgres:5432/webarchiver" in compose
    assert "WEBARCHIVER_LOCAL_ARTIFACT_ROOT: /app/data/artifacts" in compose
    assert "WEBARCHIVER_CODEX_PROVIDER_ID: ${WEBARCHIVER_CODEX_PROVIDER_ID:-}" in compose
    assert '"${WEBARCHIVER_HTTP_PORT:-8000}:8000"' in compose
    assert "http://127.0.0.1:8000/health" in compose
    assert "${CODEX_HOME:-/root/.codex}:/root/.codex:ro" in compose
    assert "postgres:" in compose
    assert "postgres:16" in compose
    assert "POSTGRES_DB: webarchiver" in compose
    assert "POSTGRES_USER: webarchiver" in compose
    assert "POSTGRES_PASSWORD: webarchiver" in compose
    assert '"5432:5432"' in compose
    assert "pg_isready -U webarchiver -d webarchiver" in compose


def test_docker_compose_defines_optional_frontier_worker_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "frontier-worker:" in compose
    assert 'profiles: ["frontier-worker"]' in compose
    assert "webarchiver frontier-worker-daemon" in compose
    assert 'alembic upgrade head && exec webarchiver frontier-worker-daemon' in compose
    assert "WEBARCHIVER_FRONTIER_WORKER_ID: ${WEBARCHIVER_FRONTIER_WORKER_ID:-worker-local-0}" in compose
    assert "WEBARCHIVER_FRONTIER_WORKER_SHARD_ID: ${WEBARCHIVER_FRONTIER_WORKER_SHARD_ID:-0}" in compose
    assert (
        "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS:-1}"
        in compose
    )
    assert (
        "WEBARCHIVER_FRONTIER_WORKER_LEASE_DURATION_SECONDS: "
        "${WEBARCHIVER_FRONTIER_WORKER_LEASE_DURATION_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_FRONTIER_WORKER_HEARTBEAT_INTERVAL_SECONDS: "
        "${WEBARCHIVER_FRONTIER_WORKER_HEARTBEAT_INTERVAL_SECONDS:-10}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_FRONTIER_WORKER_ID}\"" in compose
    assert "--shard-id \"$${WEBARCHIVER_FRONTIER_WORKER_SHARD_ID}\"" in compose


def test_docker_compose_defines_optional_background_maintenance_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "background-maintenance:" in compose
    assert 'profiles: ["background-maintenance"]' in compose
    assert "webarchiver background-maintenance-daemon" in compose
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED: ${WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED:-true}" in compose
    assert (
        "WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED: "
        "${WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED:-true}"
        in compose
    )
    assert "WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS: ${WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS:-5}" in compose
    assert "WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE: ${WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE:-500}" in compose
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS: ${WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS:-}" in compose
    assert (
        "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT: "
        "${WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT:-3}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE: "
        "${WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS:-60}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS:-60}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS:-120}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER:-50}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT:-1000}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP:-default}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD:-false}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS:-60}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT:-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT:-1000}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP:-default}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD:-false}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP: "
        "${WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP:-default}"
        in compose
    )
    assert (
        "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS: "
        "${WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS:-3600}"
        in compose
    )
    assert (
        "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE: "
        "${WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE:-10}"
        in compose
    )


def test_docker_compose_defines_optional_generated_site_crawler_schedule_worker_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "generated-site-crawler-schedule-worker:" in compose
    assert 'profiles: ["generated-site-crawler-schedule-worker"]' in compose
    assert "webarchiver generated-site-crawler-schedule-worker-daemon" in compose
    assert (
        "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_ID: "
        "${WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_ID:-site-crawler-schedule-worker-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_INTERVAL_SECONDS:-1}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_VISIBILITY_TIMEOUT_SECONDS: "
        "${WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_VISIBILITY_TIMEOUT_SECONDS:-300}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_ID}\"" in compose
    assert (
        "--visibility-timeout-seconds "
        "\"$${WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_VISIBILITY_TIMEOUT_SECONDS}\""
        in compose
    )


def test_docker_compose_defines_optional_generated_prompt_model_offline_replay_worker_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "generated-prompt-model-offline-replay-worker:" in compose
    assert 'profiles: ["generated-prompt-model-offline-replay-worker"]' in compose
    assert "webarchiver generated-prompt-model-offline-replay-worker-daemon" in compose
    assert (
        "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_ID: "
        "${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_ID:-prompt-model-offline-replay-worker-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_TICK_INTERVAL_SECONDS:-5}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_VISIBILITY_TIMEOUT_SECONDS: "
        "${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_VISIBILITY_TIMEOUT_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_MIN_PASS_RATE: "
        "${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_MIN_PASS_RATE:-0.8}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_ID}\"" in compose
    assert (
        "--visibility-timeout-seconds "
        "\"$${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_VISIBILITY_TIMEOUT_SECONDS}\""
        in compose
    )
    assert "--min-pass-rate \"$${WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_MIN_PASS_RATE}\"" in compose


def test_docker_compose_defines_optional_generated_learning_snapshot_export_worker_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "generated-learning-snapshot-export-worker:" in compose
    assert 'profiles: ["generated-learning-snapshot-export-worker"]' in compose
    assert "webarchiver generated-learning-snapshot-export-worker-daemon" in compose
    assert (
        "WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_ID: "
        "${WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_ID:-learning-snapshot-export-worker-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_TICK_INTERVAL_SECONDS:-5}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_VISIBILITY_TIMEOUT_SECONDS: "
        "${WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_VISIBILITY_TIMEOUT_SECONDS:-300}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_ID}\"" in compose
    assert (
        "--visibility-timeout-seconds "
        "\"$${WEBARCHIVER_GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_VISIBILITY_TIMEOUT_SECONDS}\""
        in compose
    )


def test_docker_compose_defines_optional_generated_payload_quality_notification_worker_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "generated-payload-quality-notification-worker:" in compose
    assert 'profiles: ["generated-payload-quality-notification-worker"]' in compose
    assert "webarchiver generated-site-crawler-payload-quality-alert-notification-worker-daemon" in compose
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_ID: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_ID:-payload-quality-notification-worker-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_MAX_NOTIFICATIONS_PER_TICK: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_MAX_NOTIFICATIONS_PER_TICK:-1}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_WEBHOOK_URL: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_WEBHOOK_URL:-}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_SEND: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_SEND:-false}"
        in compose
    )
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_TIMEOUT_SECONDS: "
        "${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_TIMEOUT_SECONDS:-5}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_ID}\"" in compose
    assert "--webhook-url-env WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_WEBHOOK_URL" in compose
    assert "--webhook-url \"$${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_WEBHOOK_URL}\"" not in compose
    assert 'SEND_FLAG="--send"' in compose
    assert (
        "--retry-delay-seconds "
        "\"$${WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_RETRY_DELAY_SECONDS}\""
        in compose
    )


def test_docker_compose_defines_optional_search_indexer_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "search-indexer:" in compose
    assert 'profiles: ["search-indexer"]' in compose
    assert "webarchiver search-indexer-daemon" in compose
    assert "WEBARCHIVER_SEARCH_INDEXER_WORKER_ID: ${WEBARCHIVER_SEARCH_INDEXER_WORKER_ID:-search-indexer-local-0}" in compose
    assert "WEBARCHIVER_SEARCH_INDEXER_BATCH_SIZE: ${WEBARCHIVER_SEARCH_INDEXER_BATCH_SIZE:-500}" in compose
    assert (
        "WEBARCHIVER_SEARCH_INDEXER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEXER_TICK_INTERVAL_SECONDS:-5}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_SEARCH_INDEXER_WORKER_ID}\"" in compose
    assert "--batch-size \"$${WEBARCHIVER_SEARCH_INDEXER_BATCH_SIZE}\"" in compose


def test_docker_compose_defines_optional_search_index_work_item_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "search-index-work-item:" in compose
    assert 'profiles: ["search-index-work-item"]' in compose
    assert "webarchiver search-index-work-item-daemon" in compose
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_ID: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_ID:-search-index-work-item-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_TICK_INTERVAL_SECONDS:-5}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_VISIBILITY_TIMEOUT_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_VISIBILITY_TIMEOUT_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RETRY_DELAY_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RETRY_DELAY_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK:-1}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_GROUP: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_GROUP:-default}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_LEASE_DURATION_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_LEASE_DURATION_SECONDS:-30}"
        in compose
    )
    assert (
        "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_HEARTBEAT_INTERVAL_SECONDS: "
        "${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_HEARTBEAT_INTERVAL_SECONDS:-10}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_ID}\"" in compose
    assert "--worker-group \"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_GROUP}\"" in compose
    assert (
        "--worker-lease-duration-seconds "
        "\"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_LEASE_DURATION_SECONDS}\""
        in compose
    )
    assert (
        "--worker-heartbeat-interval-seconds "
        "\"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_HEARTBEAT_INTERVAL_SECONDS}\""
        in compose
    )
    assert (
        "--visibility-timeout-seconds "
        "\"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_VISIBILITY_TIMEOUT_SECONDS}\""
        in compose
    )
    assert "--retry-delay-seconds \"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RETRY_DELAY_SECONDS}\"" in compose
    assert "--max-work-items-per-tick \"$${WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK}\"" in compose


def test_docker_compose_defines_optional_artifact_storage_fixity_sample_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-fixity-sample:" in compose
    assert 'profiles: ["artifact-storage-fixity-sample"]' in compose
    assert "webarchiver artifact-storage-fixity-sample-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_WORKER_ID:-artifact-storage-fixity-sample-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_TICK_INTERVAL_SECONDS:-3600}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DAILY_SAMPLE_RATE: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DAILY_SAMPLE_RATE:-0.001}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_ROLLING_RESCAN_INTERVAL_DAYS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_ROLLING_RESCAN_INTERVAL_DAYS:-365}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DIGEST_PREFIX_LENGTH: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DIGEST_PREFIX_LENGTH:-16}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_LIMIT: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_LIMIT:-100}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_WORKER_ID}\"" in compose
    assert (
        "--daily-sample-rate "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DAILY_SAMPLE_RATE}\""
        in compose
    )
    assert "--limit \"$${WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_LIMIT}\"" in compose


def test_docker_compose_defines_optional_artifact_storage_payload_fixity_verifier_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-payload-fixity-verifier:" in compose
    assert 'profiles: ["artifact-storage-payload-fixity-verifier"]' in compose
    assert "webarchiver artifact-storage-payload-fixity-verifier-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_WORKER_ID:-"
        "artifact-storage-payload-fixity-verifier-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_TICK_INTERVAL_SECONDS:-3600}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DAILY_SAMPLE_RATE: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DAILY_SAMPLE_RATE:-0.001}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_MAX_PAYLOAD_BYTES: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_MAX_PAYLOAD_BYTES:-10485760}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_WORKER_ID}\"" in compose
    assert (
        "--daily-sample-rate "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DAILY_SAMPLE_RATE}\""
        in compose
    )
    assert "--max-payload-bytes \"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_MAX_PAYLOAD_BYTES}\"" in compose


def test_docker_compose_defines_optional_artifact_storage_payload_fixity_work_item_verifier_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-payload-fixity-work-item-verifier:" in compose
    assert 'profiles: ["artifact-storage-payload-fixity-work-item-verifier"]' in compose
    assert "webarchiver artifact-storage-payload-fixity-work-item-verifier-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_WORKER_ID:-"
        "artifact-storage-payload-fixity-work-item-verifier-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_TICK_INTERVAL_SECONDS:-60}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_VISIBILITY_TIMEOUT_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_VISIBILITY_TIMEOUT_SECONDS:-300}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_MAX_PAYLOAD_BYTES: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_MAX_PAYLOAD_BYTES:-10485760}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_WORKER_ID}\"" in compose
    assert (
        "--visibility-timeout-seconds "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_VISIBILITY_TIMEOUT_SECONDS}\""
        in compose
    )
    assert (
        "--retry-delay-seconds "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_RETRY_DELAY_SECONDS}\""
        in compose
    )


def test_docker_compose_defines_optional_artifact_storage_payload_fixity_work_item_reclaim_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-payload-fixity-work-item-reclaim:" in compose
    assert 'profiles: ["artifact-storage-payload-fixity-work-item-reclaim"]' in compose
    assert "webarchiver artifact-storage-payload-fixity-work-item-reclaim-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_WORKER_ID:-"
        "artifact-storage-payload-fixity-work-item-reclaim-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_TICK_INTERVAL_SECONDS:-60}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_LIMIT: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_LIMIT:-100}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_WORKER_ID}\"" in compose
    assert "--limit \"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_LIMIT}\"" in compose
    assert (
        "--retry-delay-seconds "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS}\""
        in compose
    )


def test_docker_compose_defines_optional_artifact_storage_deletion_plan_page_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-deletion-plan-page:" in compose
    assert 'profiles: ["artifact-storage-deletion-plan-page"]' in compose
    assert "webarchiver artifact-storage-deletion-plan-page-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_WORKER_ID:-artifact-storage-deletion-plan-page-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_PREFIX: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_PREFIX:-}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_LIMIT: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_LIMIT:-1000}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_CURSOR: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_CURSOR:-}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_MIN_AGE_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_MIN_AGE_SECONDS:-86400}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_TICK_INTERVAL_SECONDS:-60}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_WORKER_ID}\"" in compose
    assert "--prefix \"$${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_PREFIX}\"" in compose
    assert "--limit \"$${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_LIMIT}\"" in compose
    assert "--cursor \"$${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_CURSOR}\"" in compose
    assert "--min-age-seconds \"$${WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_MIN_AGE_SECONDS}\"" in compose


def test_docker_compose_defines_optional_artifact_storage_missing_reference_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-missing-reference:" in compose
    assert 'profiles: ["artifact-storage-missing-reference"]' in compose
    assert "webarchiver artifact-storage-missing-reference-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_WORKER_ID:-artifact-storage-missing-reference-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_PREFIX: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_PREFIX:-}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_LIMIT: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_LIMIT:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_TICK_INTERVAL_SECONDS:-3600}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_WORKER_ID}\"" in compose
    assert "--prefix \"$${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_PREFIX}\"" in compose
    assert "--limit \"$${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_LIMIT}\"" in compose
    assert (
        "--tick-interval-seconds "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_TICK_INTERVAL_SECONDS}\""
        in compose
    )


def test_docker_compose_defines_optional_artifact_storage_object_lock_readiness_profile() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "artifact-storage-object-lock-readiness:" in compose
    assert 'profiles: ["artifact-storage-object-lock-readiness"]' in compose
    assert "webarchiver artifact-storage-object-lock-readiness-daemon" in compose
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_WORKER_ID: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_WORKER_ID:-"
        "artifact-storage-object-lock-readiness-local-0}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_LIMIT: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_LIMIT:-100}"
        in compose
    )
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_TICK_INTERVAL_SECONDS: "
        "${WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_TICK_INTERVAL_SECONDS:-3600}"
        in compose
    )
    assert "--worker-id \"$${WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_WORKER_ID}\"" in compose
    assert "--limit \"$${WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_LIMIT}\"" in compose
    assert (
        "--tick-interval-seconds "
        "\"$${WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_TICK_INTERVAL_SECONDS}\""
        in compose
    )


def test_dockerfile_defines_app_runtime_entrypoint() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim" in dockerfile
    assert "pip install --no-cache-dir -e ." in dockerfile
    assert "alembic.ini" in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert 'CMD ["webarchiver", "serve"]' in dockerfile


def test_dockerignore_excludes_local_runtime_and_worktree_noise() -> None:
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert ".git" in dockerignore
    assert ".worktrees" in dockerignore
    assert "__pycache__" in dockerignore
    assert ".pytest_cache" in dockerignore
    assert ".env" in dockerignore


def test_repository_does_not_define_github_actions_workflows() -> None:
    workflows_dir = ROOT / ".github" / "workflows"
    assert not workflows_dir.exists(), (
        "Repository owner policy: no GitHub Actions workflows. "
        "See docs/productization-readiness.md."
    )


def test_makefile_exposes_productization_operator_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert ".PHONY:" in makefile
    assert "test:" in makefile
    assert "\tenv -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q" in makefile
    assert "productize: test local-readiness local-gate" in makefile
    assert "postgres-up:" in makefile
    assert "\tdocker compose up -d postgres" in makefile
    assert "app-up:" in makefile
    assert "\tdocker compose up --build app" in makefile
    assert "compose-config:" in makefile
    assert "\tdocker compose config" in makefile
    assert "migrate:" in makefile
    assert "\talembic upgrade head" in makefile
    assert "bootstrap:" in makefile
    assert "\tpython3 -m webarchiver.main bootstrap" in makefile
    assert "readiness:" in makefile
    assert "\tpython3 -m webarchiver.main readiness-snapshot" in makefile
    assert "ai-status:" in makefile
    assert "\tpython3 -m webarchiver.main ai-provider-status" in makefile
    assert "ai-smoke:" in makefile
    assert "\tpython3 -m webarchiver.main ai-provider-smoke" in makefile
    assert "gate:" in makefile
    assert "\tpython3 -m webarchiver.main productization-gate" in makefile
    assert "secret:" in makefile
    assert "\tpython3 -m webarchiver.main generate-secret-key" in makefile


def test_makefile_exposes_local_no_docker_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "local-db-status:" in makefile
    assert "\tpg_isready -h localhost -p 5432 -U webarchiver -d webarchiver" in makefile
    assert "local-install:" in makefile
    assert "\tpython3 -m pip install -e .[dev]" in makefile
    assert "local-migrate:" in makefile
    assert "\t@$(LOCAL_ENV_SOURCE) alembic upgrade head" in makefile
    assert "local-bootstrap:" in makefile
    assert "\t@$(LOCAL_ENV_SOURCE) python3 -m webarchiver.main bootstrap" in makefile
    assert "local-setup: local-db-status local-migrate local-bootstrap" in makefile
    assert "local-serve:" in makefile
    assert "\t@$(LOCAL_ENV_SOURCE) WEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main serve" in makefile


def test_productization_readiness_doc_lists_gates_and_known_blockers() -> None:
    doc = (ROOT / "docs" / "productization-readiness.md").read_text(encoding="utf-8")

    assert "python3 -m pytest -q" in doc
    assert "docker compose config" in doc
    assert "python3 -m webarchiver.main productization-gate" in doc
    assert "AI provider live smoke" in doc
    assert "PostgreSQL" in doc
    assert "WEBARCHIVER_SECRET_KEY" in doc
    assert "${WEBARCHIVER_HTTP_PORT:-8000}" in doc
    assert "Do not mark the project productized until every gate is green." in doc


def test_env_example_documents_productization_gate_inputs() -> None:
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver" in env_example
    assert "WEBARCHIVER_LOCAL_READINESS_MODE=true" in env_example
    assert "WEBARCHIVER_CODEX_CONFIG_PATH=/root/.codex/config.toml" in env_example
    assert "WEBARCHIVER_CODEX_PROVIDER_ID=" in env_example
    assert "CODEX_HOME=/root/.codex" in env_example
    assert "WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS=20" in env_example
    assert "WEBARCHIVER_AI_RESPONSE_CACHE_BACKEND=memory" in env_example
    assert "WEBARCHIVER_AI_RESPONSE_CACHE_DIR=.artifacts/ai-response-cache" in env_example
    assert "WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRY_BYTES=262144" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED=false" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE=generatedscripts" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_TOKENS=" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_COST=" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_LOOKBACK_SECONDS=3600" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_LIMIT=1000" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_PROVIDER=" in env_example
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_MODEL=" in env_example
    assert "WEBARCHIVER_LOCAL_ARTIFACT_ROOT=.artifacts" in env_example
    assert "WEBARCHIVER_HTTP_PORT=8000" in env_example
    assert "WEBARCHIVER_TRIAL_DATABASE_URL=" in env_example
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED=false" in env_example
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED=false" in env_example
    assert "WEBARCHIVER_LEASE_RECLAIM_INTERVAL_SECONDS=5" in env_example
    assert "WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS=5" in env_example
    assert "WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE=500" in env_example
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS=" in env_example
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT=3" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS=300" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS=300" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS=300" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS=60" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT=100" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS=60" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS=120" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER=50" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT=1000" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP=default" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD=false" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS=60" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT=100" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT=0" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT=1000" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP=default" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD=false" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS=30" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE=100" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP=default" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK=1" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_GROUP=default" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_LEASE_DURATION_SECONDS=30" in env_example
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_HEARTBEAT_INTERVAL_SECONDS=10" in env_example
    assert "WEBARCHIVER_FRONTIER_WORKER_ID=worker-local-0" in env_example
    assert "WEBARCHIVER_FRONTIER_WORKER_SHARD_ID=0" in env_example
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS=1" in env_example
    assert "WEBARCHIVER_FRONTIER_WORKER_LEASE_DURATION_SECONDS=30" in env_example
    assert "WEBARCHIVER_FRONTIER_WORKER_HEARTBEAT_INTERVAL_SECONDS=10" in env_example
    assert (
        "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_ID="
        "site-crawler-schedule-worker-local-0"
        in env_example
    )
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_INTERVAL_SECONDS=1" in env_example
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_VISIBILITY_TIMEOUT_SECONDS=300" in env_example
    assert (
        "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_ID="
        "prompt-model-offline-replay-worker-local-0"
        in env_example
    )
    assert "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_TICK_INTERVAL_SECONDS=5" in env_example
    assert "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_VISIBILITY_TIMEOUT_SECONDS=300" in env_example
    assert "WEBARCHIVER_GENERATED_PROMPT_MODEL_OFFLINE_REPLAY_WORKER_MIN_PASS_RATE=0.8" in env_example
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_ID="
        "payload-quality-notification-worker-local-0"
        in env_example
    )
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_TARGET_KEY=" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_WEBHOOK_URL=" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_SEND=false" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_ALLOW_INSECURE_HTTP=false" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_TIMEOUT_SECONDS=5" in env_example
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_TICK_INTERVAL_SECONDS=5" in env_example
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_VISIBILITY_TIMEOUT_SECONDS=300"
        in env_example
    )
    assert "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_RETRY_DELAY_SECONDS=300" in env_example
    assert (
        "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_MAX_NOTIFICATIONS_PER_TICK=1"
        in env_example
    )
    assert "WEBARCHIVER_SEARCH_INDEXER_WORKER_ID=search-indexer-local-0" in env_example
    assert "WEBARCHIVER_SEARCH_INDEXER_BATCH_SIZE=500" in env_example
    assert "WEBARCHIVER_SEARCH_INDEXER_TICK_INTERVAL_SECONDS=5" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_WORKER_ID=artifact-storage-fixity-sample-local-0" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_TICK_INTERVAL_SECONDS=3600" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DAILY_SAMPLE_RATE=0.001" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_ROLLING_RESCAN_INTERVAL_DAYS=365" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DIGEST_PREFIX_LENGTH=16" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_LIMIT=100" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_WORKER_ID="
        "artifact-storage-payload-fixity-verifier-local-0"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_TICK_INTERVAL_SECONDS=3600" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DAILY_SAMPLE_RATE=0.001" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_ROLLING_RESCAN_INTERVAL_DAYS=365"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DIGEST_PREFIX_LENGTH=16" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_LIMIT=100" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_MAX_PAYLOAD_BYTES=10485760" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_WORKER_ID="
        "artifact-storage-payload-fixity-work-item-verifier-local-0"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_TICK_INTERVAL_SECONDS=60" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_VISIBILITY_TIMEOUT_SECONDS=300"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_DIGEST_PREFIX_LENGTH=16" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_MAX_PAYLOAD_BYTES=10485760" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_RETRY_DELAY_SECONDS=300" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_WORKER_ID="
        "artifact-storage-payload-fixity-work-item-reclaim-local-0"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_TICK_INTERVAL_SECONDS=60" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_LIMIT=100" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS=0" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_WORKER_ID="
        "artifact-storage-deletion-plan-page-local-0"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_PREFIX=" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_LIMIT=1000" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_CURSOR=" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_MIN_AGE_SECONDS=86400" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_TICK_INTERVAL_SECONDS=60" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_WORKER_ID="
        "artifact-storage-missing-reference-local-0"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_PREFIX=" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_LIMIT=100" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_TICK_INTERVAL_SECONDS=3600" in env_example
    assert (
        "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_WORKER_ID="
        "artifact-storage-object-lock-readiness-local-0"
        in env_example
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_LIMIT=100" in env_example
    assert "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_TICK_INTERVAL_SECONDS=3600" in env_example
