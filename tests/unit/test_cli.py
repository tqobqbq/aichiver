from __future__ import annotations

from datetime import UTC, datetime
import json
import sys
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from webarchiver.main import build_parser, main, run_background_maintenance_daemon, run_frontier_worker_daemon, run_generated_learning_snapshot_export_worker_daemon, run_generated_prompt_model_offline_replay_worker_daemon, run_generated_site_crawler_frontier_payload_extraction_writer_daemon, run_generated_site_crawler_schedule_worker_daemon, run_generated_site_crawler_selector_drift_repair_planner_daemon
from webarchiver.settings import Settings


def test_parser_includes_bootstrap_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["bootstrap"])

    assert args.command == "bootstrap"


def test_parser_includes_ai_provider_status_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["ai-provider-status"])

    assert args.command == "ai-provider-status"


def test_parser_includes_ai_provider_smoke_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["ai-provider-smoke"])

    assert args.command == "ai-provider-smoke"


def test_parser_includes_ai_response_cache_maintenance_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "ai-response-cache-maintenance",
            "--cache-dir",
            "/tmp/cache",
            "--ttl-seconds",
            "3600",
            "--max-entry-bytes",
            "262144",
            "--limit",
            "25",
            "--apply",
        ]
    )

    assert args.command == "ai-response-cache-maintenance"
    assert args.cache_dir == "/tmp/cache"
    assert args.ttl_seconds == 3600
    assert args.max_entry_bytes == 262144
    assert args.limit == 25
    assert args.apply is True


def test_parser_includes_generated_prompt_model_offline_replay_worker_daemon() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-prompt-model-offline-replay-worker-daemon",
            "--worker-id",
            "offline-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--min-pass-rate",
            "0.9",
            "--no-complete",
            "--max-ticks",
            "1",
        ]
    )

    assert args.command == "generated-prompt-model-offline-replay-worker-daemon"
    assert args.worker_id == "offline-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 120
    assert args.min_pass_rate == 0.9
    assert args.no_complete is True
    assert args.max_ticks == 1


def test_parser_includes_generated_learning_snapshot_export_worker_daemon() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-learning-snapshot-export-worker-daemon",
            "--worker-id",
            "snapshot-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--no-complete",
            "--max-ticks",
            "1",
        ]
    )

    assert args.command == "generated-learning-snapshot-export-worker-daemon"
    assert args.worker_id == "snapshot-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 120
    assert args.no_complete is True
    assert args.max_ticks == 1


def test_parser_includes_productization_gate_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["productization-gate"])

    assert args.command == "productization-gate"


def test_parser_includes_generate_secret_key_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["generate-secret-key"])

    assert args.command == "generate-secret-key"


def test_parser_includes_readiness_snapshot_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["readiness-snapshot"])

    assert args.command == "readiness-snapshot"


def test_parser_includes_background_maintenance_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["background-maintenance-daemon", "--max-run-seconds", "0.1"])

    assert args.command == "background-maintenance-daemon"
    assert args.max_run_seconds == 0.1
    assert args.respect_enabled_env is False


def test_parser_includes_storage_audit_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--prefix", "get-artifacts/", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.delete is False
    assert args.min_age_seconds == 0








































def test_parser_includes_search_reindex_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["search-reindex", "--limit", "25"])

    assert args.command == "search-reindex"
    assert args.limit == 25


























def test_parser_includes_artifact_storage_missing_reference_repair_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-missing-reference-repair",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--apply",
        ]
    )

    assert args.command == "artifact-storage-missing-reference-repair"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 25
    assert args.apply is True








def test_parser_includes_frontier_reclaim_expired_claims_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["frontier-reclaim-expired-claims", "--limit", "25"])

    assert args.command == "frontier-reclaim-expired-claims"
    assert args.limit == 25


def test_parser_includes_frontier_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-worker-daemon",
            "--worker-id",
            "worker-a",
            "--shard-id",
            "7",
            "--crawl-job-id",
            "30",
            "--tick-interval-seconds",
            "0.5",
            "--lease-duration-seconds",
            "60",
            "--heartbeat-interval-seconds",
            "15",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "frontier-worker-daemon"
    assert args.worker_id == "worker-a"
    assert args.shard_id == 7
    assert args.crawl_job_id == 30
    assert args.tick_interval_seconds == 0.5
    assert args.lease_duration_seconds == 60
    assert args.heartbeat_interval_seconds == 15
    assert args.max_ticks == 2


def test_parser_includes_generated_site_crawler_schedule_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-schedule-worker-daemon",
            "--worker-id",
            "site-worker-a",
            "--tick-interval-seconds",
            "0.25",
            "--visibility-timeout-seconds",
            "120",
            "--max-ticks",
            "2",
            "--complete-blocked-plan",
            "--launch-ready-plan-crawl-job",
            "--enqueue-ready-plan-seeds",
            "--advance-terminal-cursor",
        ]
    )

    assert args.command == "generated-site-crawler-schedule-worker-daemon"
    assert args.worker_id == "site-worker-a"
    assert args.tick_interval_seconds == 0.25
    assert args.visibility_timeout_seconds == 120
    assert args.max_ticks == 2
    assert args.complete_blocked_plan is True
    assert args.launch_ready_plan_crawl_job is True
    assert args.enqueue_ready_plan_seeds is True
    assert args.advance_terminal_cursor is True


def test_parser_includes_generated_site_crawler_selector_drift_repair_planner_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-selector-drift-repair-planner-daemon",
            "--worker-id",
            "repair-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--max-ticks",
            "3",
        ]
    )

    assert args.command == "generated-site-crawler-selector-drift-repair-planner-daemon"
    assert args.worker_id == "repair-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 180
    assert args.max_ticks == 3


def test_parser_includes_generated_site_crawler_frontier_payload_extraction_writer_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-frontier-payload-extraction-writer-daemon",
            "--crawler-id",
            "41",
            "--worker-id",
            "payload-worker-a",
            "--tick-interval-seconds",
            "0.25",
            "--limit",
            "25",
            "--max-source-bytes",
            "1024",
            "--max-text-chars",
            "500",
            "--apply",
            "--use-work-items",
            "--worker-group",
            "primary",
            "--worker-lease-duration-seconds",
            "60",
            "--worker-heartbeat-interval-seconds",
            "15",
            "--disable-worker-lease",
            "--visibility-timeout-seconds",
            "120",
            "--retry-delay-seconds",
            "30",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "generated-site-crawler-frontier-payload-extraction-writer-daemon"
    assert args.crawler_id == 41
    assert args.worker_id == "payload-worker-a"
    assert args.tick_interval_seconds == 0.25
    assert args.limit == 25
    assert args.max_source_bytes == 1024
    assert args.max_text_chars == 500
    assert args.apply is True
    assert args.use_work_items is True
    assert args.worker_group == "primary"
    assert args.worker_lease_duration_seconds == 60
    assert args.worker_heartbeat_interval_seconds == 15
    assert args.disable_worker_lease is True
    assert args.visibility_timeout_seconds == 120
    assert args.retry_delay_seconds == 30
    assert args.max_ticks == 2


def test_parser_includes_generated_site_crawler_payload_extraction_work_item_commands() -> None:
    parser = build_parser()

    heartbeat_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-work-item-heartbeat",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--worker-stage",
            "reading_source",
        ]
    )
    renew_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-work-item-renew",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--visibility-timeout-seconds",
            "120",
        ]
    )
    liveness_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-work-item-liveness-profile",
            "--heartbeat-stale-after-seconds",
            "90",
            "--limit",
            "25",
        ]
    )

    assert heartbeat_args.command == "generated-site-crawler-payload-extraction-work-item-heartbeat"
    assert heartbeat_args.work_item_id == 801
    assert heartbeat_args.worker_id == "payload-worker-a"
    assert heartbeat_args.claim_token == "claim-token-a"
    assert heartbeat_args.worker_stage == "reading_source"
    assert renew_args.command == "generated-site-crawler-payload-extraction-work-item-renew"
    assert renew_args.work_item_id == 801
    assert renew_args.visibility_timeout_seconds == 120
    assert liveness_args.command == "generated-site-crawler-payload-extraction-work-item-liveness-profile"
    assert liveness_args.heartbeat_stale_after_seconds == 90
    assert liveness_args.limit == 25


def test_parser_includes_generated_site_crawler_payload_extraction_worker_lease_commands() -> None:
    parser = build_parser()

    acquire_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-acquire",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-duration-seconds",
            "60",
            "--heartbeat-interval-seconds",
            "15",
        ]
    )
    renew_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-renew",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ]
    )
    release_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-release",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ]
    )
    expire_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-expire-stale",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ]
    )
    liveness_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-liveness-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ]
    )
    fleet_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-fleet-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
            "--heartbeat-stale-after-seconds",
            "90",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
        ]
    )

    assert acquire_args.command == "generated-site-crawler-payload-extraction-worker-lease-acquire"
    assert acquire_args.worker_id == "payload-worker-a"
    assert acquire_args.worker_group == "primary"
    assert acquire_args.lease_duration_seconds == 60
    assert acquire_args.heartbeat_interval_seconds == 15
    assert renew_args.command == "generated-site-crawler-payload-extraction-worker-lease-renew"
    assert renew_args.lease_generation == 3
    assert release_args.command == "generated-site-crawler-payload-extraction-worker-lease-release"
    assert release_args.lease_generation == 3
    assert expire_args.command == "generated-site-crawler-payload-extraction-worker-lease-expire-stale"
    assert expire_args.worker_group == "primary"
    assert expire_args.limit == 25
    assert liveness_args.command == "generated-site-crawler-payload-extraction-worker-lease-liveness-profile"
    assert liveness_args.worker_group == "primary"
    assert liveness_args.limit == 25
    assert fleet_args.command == "generated-site-crawler-payload-extraction-worker-fleet-profile"
    assert fleet_args.worker_group == "primary"
    assert fleet_args.limit == 25
    assert fleet_args.heartbeat_stale_after_seconds == 90
    assert fleet_args.target_ready_backlog_per_worker == 10
    assert fleet_args.max_recommended_worker_count == 200


def test_main_print_config_redacts_sensitive_values(capsys) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://main:db-secret@localhost/db",
        trial_database_url="postgresql+psycopg://trial:trial-secret@localhost/db",
        secret_key="super-secret-key",
        s3_access_key_id="access-key-id",
        s3_secret_access_key="s3-secret",
    )

    with patch.object(sys, "argv", ["webarchiver", "print-config"]), patch(
        "webarchiver.main.get_settings",
        return_value=settings,
    ):
        main()

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["database_url"] == "[REDACTED]"
    assert payload["trial_database_url"] == "[REDACTED]"
    assert payload["secret_key"] == "[REDACTED]"
    assert payload["s3_access_key_id"] == "[REDACTED]"
    assert payload["s3_secret_access_key"] == "[REDACTED]"
    assert payload["host"] == "0.0.0.0"
    assert "db-secret" not in output
    assert "trial-secret" not in output
    assert "super-secret-key" not in output
    assert "access-key-id" not in output
    assert "s3-secret" not in output


def test_main_ai_provider_status_prints_sanitized_provider_status(capsys) -> None:
    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "provider_id": "codex_local",
        "provider_name": "codex-local",
        "base_url": "https://codex-compatible.example/v1",
        "wire_api": "responses",
        "config_path": "/tmp/config.toml",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-status"]), patch(
        "webarchiver.main.build_ai_provider_status",
        return_value=provider_status,
    ) as build_status:
        main()

    build_status.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"status": "configured"' in output
    assert '"api_key_configured": true' in output
    assert '"api_key_source": "codex_auth_json"' in output
    sanitized_field_names = output.replace("api_key_configured", "").replace("api_key_source", "")
    assert "api_key" not in sanitized_field_names


def test_main_readiness_snapshot_prints_payload_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    payload = {
        "readiness_summary": {
            "status": "not_ready",
            "reasons": ["production secret key is not configured"],
            "checks": {"production_secret_configured": False},
        },
    }

    with patch.object(sys, "argv", ["webarchiver", "readiness-snapshot"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.build_readiness_snapshot", return_value=payload) as build_snapshot:
        main()

    session_factory.assert_called_once_with()
    build_snapshot.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload

def test_main_readiness_snapshot_prints_structured_error_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    leaked_key = "sk-" + ("a" * 24)

    with patch.object(sys, "argv", ["webarchiver", "readiness-snapshot"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.build_readiness_snapshot",
        side_effect=RuntimeError(f"database unavailable for {leaked_key}"),
    ) as build_snapshot:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    session_factory.assert_called_once_with()
    build_snapshot.assert_called_once_with(db)
    db.close.assert_called_once_with()
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "status": "error",
        "command": "readiness-snapshot",
        "error_kind": "RuntimeError",
        "message": "database unavailable for [REDACTED]",
    }
    assert leaked_key not in str(payload)


def test_main_ai_provider_smoke_prints_sanitized_smoke_result(capsys) -> None:
    smoke_result = {
        "status": "ok",
        "stage": "summarize_page",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": True,
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-smoke"]), patch(
        "webarchiver.main.build_ai_provider_smoke",
        return_value=smoke_result,
    ) as build_smoke:
        main()

    build_smoke.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"stage": "summarize_page"' in output
    assert "api_key" not in output


def test_main_ai_provider_smoke_exits_nonzero_on_error(capsys) -> None:
    smoke_result = {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "LLMProviderError",
        "message": "model request failed: PermissionDeniedError status_code=403 code=insufficient_quota",
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-smoke"]), patch(
        "webarchiver.main.build_ai_provider_smoke",
        return_value=smoke_result,
    ) as build_smoke:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    build_smoke.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"status": "error"' in output
    assert "insufficient_quota" in output


def test_main_productization_gate_prints_gate_and_exits_zero_when_ready(capsys) -> None:
    gate = {
        "status": "ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_live_smoke": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["Productization gate checks are ready"],
    }

    with patch.object(sys, "argv", ["webarchiver", "productization-gate"]), patch(
        "webarchiver.main.build_productization_gate",
        return_value=gate,
    ) as build_gate:
        main()

    build_gate.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == gate


def test_main_ai_response_cache_maintenance_prints_profile(capsys) -> None:
    expected = {
        "profile": "webarchiver-ai-provider-local-json-response-cache-maintenance-v1",
        "deleted_entry_count": 2,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "ai-response-cache-maintenance",
            "--cache-dir",
            "/tmp/cache",
            "--ttl-seconds",
            "60",
            "--max-entry-bytes",
            "4096",
            "--limit",
            "5",
            "--apply",
        ],
    ), patch(
        "webarchiver.main.ai_response_cache_maintenance_profile",
        return_value=expected,
    ) as maintenance:
        main()

    maintenance.assert_called_once_with(
        cache_dir="/tmp/cache",
        ttl_seconds=60,
        max_entry_bytes=4096,
        limit=5,
        apply=True,
    )
    assert json.loads(capsys.readouterr().out) == expected


def test_main_productization_gate_exits_nonzero_when_gate_not_ready(capsys) -> None:
    gate = {
        "status": "not_ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_live_smoke": False,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["AI provider live smoke failed"],
    }

    with patch.object(sys, "argv", ["webarchiver", "productization-gate"]), patch(
        "webarchiver.main.build_productization_gate",
        return_value=gate,
    ) as build_gate:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    build_gate.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == gate


def test_main_generate_secret_key_prints_secret_payload(capsys) -> None:
    with patch.object(sys, "argv", ["webarchiver", "generate-secret-key"]), patch(
        "webarchiver.main.generate_secret_key",
        return_value="generated-secret",
    ) as generate_secret:
        main()

    generate_secret.assert_called_once_with()
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "env": "WEBARCHIVER_SECRET_KEY",
        "value": "generated-secret",
    }


def test_generate_secret_key_returns_urlsafe_secret() -> None:
    from webarchiver.main import generate_secret_key

    secret = generate_secret_key()

    assert len(secret) >= 32
    assert "\n" not in secret
    assert " " not in secret
    assert secret not in {"change-me-in-production", "replace-with-at-least-32-random-characters"}


def test_build_productization_gate_requires_configured_provider_and_live_smoke() -> None:
    from webarchiver.main import build_productization_gate

    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    smoke = {
        "status": "summarized",
        "stage": "summarize_page",
        "summary_present": True,
        "provider_status": provider_status,
    }
    readiness = {
        "readiness_summary": {
            "status": "ready",
            "checks": {"production_secret_configured": True},
            "reasons": ["ready"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate == {
        "status": "ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_live_smoke": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["Productization gate checks are ready"],
        "ai_provider": provider_status,
        "ai_provider_smoke": smoke,
        "readiness": readiness,
    }


def test_build_productization_gate_reports_live_smoke_failure_without_leaking_secrets() -> None:
    from webarchiver.main import build_productization_gate

    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    smoke = {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "LLMProviderError",
        "message": "model request failed: PermissionDeniedError status_code=403 code=insufficient_quota",
        "api_key": "must-not-leak",
        "provider_status": provider_status,
    }
    readiness = {
        "readiness_summary": {
            "status": "ready",
            "checks": {"production_secret_configured": True},
            "reasons": ["ready"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_live_smoke": False,
        "readiness_snapshot_ready": True,
    }
    assert gate["reasons"] == ["AI provider live smoke failed"]
    assert "must-not-leak" not in str(gate)
    assert "api_key_configured" in str(gate)


def test_build_productization_gate_requires_ready_readiness_snapshot() -> None:
    from webarchiver.main import build_productization_gate

    provider_status = {"status": "configured", "api_key_configured": True}
    smoke = {"status": "summarized", "summary_present": True}
    readiness = {
        "readiness_summary": {
            "status": "not_ready",
            "checks": {"production_secret_configured": False},
            "reasons": ["production secret key is not configured"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_live_smoke": True,
        "readiness_snapshot_ready": False,
    }
    assert gate["reasons"] == ["Readiness snapshot is not ready"]
    assert gate["readiness"] == readiness


def test_build_productization_gate_returns_structured_readiness_error() -> None:
    from webarchiver.main import build_productization_gate

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value={"status": "configured", "api_key_configured": True}),
        smoke_fn=MagicMock(return_value={"status": "summarized", "summary_present": True}),
        readiness_snapshot_fn=MagicMock(side_effect=RuntimeError("database unavailable for sk-" + ("a" * 24))),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_live_smoke": True,
        "readiness_snapshot_ready": False,
    }
    assert gate["reasons"] == ["Readiness snapshot failed"]
    assert gate["readiness"] == {
        "status": "error",
        "error_kind": "RuntimeError",
        "message": "database unavailable for [REDACTED]",
    }


def test_build_ai_provider_smoke_sanitizes_provider_result() -> None:
    from webarchiver.main import build_ai_provider_smoke

    provider = MagicMock()
    config = SimpleNamespace(
        api_key="secret-value",
        api_key_source="codex_auth_json",
        public_lineage=lambda: {
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
        },
    )
    provider._config_resolver.return_value = config
    provider.summarize_page.return_value = {
        "provider": "claude",
        "stage": "summarize_page",
        "model": "gpt-5.5",
        "status": "summarized",
        "summary": "A static smoke snapshot.",
        "confidence": 0.8,
        "lineage": {
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "api_key": "must-not-leak",
            "session_token": "must-not-leak",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
            "response_schema": {"type": "object"},
        },
    }

    result = build_ai_provider_smoke(provider=provider)

    provider.summarize_page.assert_called_once()
    assert result == {
        "status": "summarized",
        "stage": "summarize_page",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": True,
        "summary_length": 24,
        "confidence": 0.8,
        "lineage": {
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
        },
        "provider_status": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
            "api_key_source": "codex_auth_json",
        },
    }
    assert "secret-value" not in str(result)


def test_build_ai_provider_smoke_rejects_empty_summary_result() -> None:
    from webarchiver.main import build_ai_provider_smoke

    provider = MagicMock()
    config = SimpleNamespace(
        api_key="secret-value",
        api_key_source="codex_auth_json",
        public_lineage=lambda: {
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
        },
    )
    provider._config_resolver.return_value = config
    provider.summarize_page.return_value = {
        "provider": "claude",
        "stage": "summarize_page",
        "model": "gpt-5.5",
        "status": "summarized",
        "summary": "   ",
        "lineage": {
            "provider_id": "aixj_vip1",
            "api_key": "must-not-leak",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
        },
    }

    result = build_ai_provider_smoke(provider=provider)

    assert result == {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "InvalidProviderOutput",
        "message": "AI provider smoke response did not include a non-empty summary",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": False,
        "summary_length": 0,
        "lineage": {
            "provider_id": "aixj_vip1",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
        },
        "provider_status": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
            "api_key_source": "codex_auth_json",
        },
    }
    assert "secret-value" not in str(result)
    assert "must-not-leak" not in str(result)


def test_build_ai_provider_smoke_returns_structured_failure_payload() -> None:
    from webarchiver.main import build_ai_provider_smoke

    provider = MagicMock()
    config = SimpleNamespace(
        api_key="secret-value",
        api_key_source="codex_auth_json",
        public_lineage=lambda: {
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
        },
    )
    provider._config_resolver.return_value = config
    provider.summarize_page.side_effect = RuntimeError("Invalid API key")

    result = build_ai_provider_smoke(provider=provider)

    assert result == {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "RuntimeError",
        "message": "Invalid API key",
        "provider_status": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
            "api_key_source": "codex_auth_json",
        },
    }
    assert "secret-value" not in str(result)


def test_build_ai_provider_smoke_redacts_secret_shaped_failure_messages() -> None:
    from webarchiver.main import build_ai_provider_smoke

    leaked_key = "sk-" + ("a" * 24)
    provider = MagicMock()
    provider.summarize_page.side_effect = RuntimeError(f"Incorrect API key: {leaked_key}")

    result = build_ai_provider_smoke(provider=provider)

    assert result["message"] == "Incorrect API key: [REDACTED]"
    assert leaked_key not in str(result)


def test_main_bootstrap_runs_archive_service_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.bootstrap.return_value = {"seed_script_count": 4}

    with patch.object(sys, "argv", ["webarchiver", "bootstrap"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.archive_service", archive_service):
        main()

    session_factory.assert_called_once_with()
    archive_service.bootstrap.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert '"seed_script_count": 4' in capsys.readouterr().out


def test_main_storage_audit_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"mode": "audit", "orphan_count": 1, "orphan_keys": ["tmp/orphan.bin"]}

    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--prefix", "tmp/", "--limit", "5"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.audit_artifact_storage", return_value=report) as audit_storage:
        main()

    session_factory.assert_called_once_with()
    audit_storage.assert_called_once_with(db, prefix="tmp/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"mode": "audit"' in output
    assert '"orphan_count": 1' in output
















































































def test_main_search_reindex_runs_rebuild_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"indexed_count": 3, "limit": 25}

    with patch.object(sys, "argv", ["webarchiver", "search-reindex", "--limit", "25"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.rebuild_search_documents", return_value=report) as rebuild_index:
        main()

    session_factory.assert_called_once_with()
    rebuild_index.assert_called_once_with(db, limit=25)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"indexed_count": 3' in output















































































































































































































def test_main_artifact_storage_missing_reference_repair_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "content-addressed-artifact-missing-reference-repair-executor-v1",
        "repaired_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-missing-reference-repair",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--apply",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.repair_missing_artifact_storage_references",
        return_value=payload,
    ) as repair:
        main()

    session_factory.assert_called_once_with()
    repair.assert_called_once_with(
        session,
        prefix="get-artifacts/",
        limit=25,
        apply_repairs=True,
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload






















def test_main_frontier_reclaim_expired_claims_runs_runner_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.frontier_runner.reclaim_expired_ready_queue_claims.return_value = [
        SimpleNamespace(
            id=12,
            url_id=4,
            url="https://example.com/page",
            lease_token="expired-token",
            status="expired",
            expires_at=datetime(2026, 5, 12, 9, 50, tzinfo=UTC),
            finished_at=datetime(2026, 5, 12, 10, 0, tzinfo=UTC),
            result_json={"status": "expired", "reason": "claim_expired"},
            created_at=datetime(2026, 5, 12, 9, 40, tzinfo=UTC),
        )
    ]

    with patch.object(sys, "argv", ["webarchiver", "frontier-reclaim-expired-claims", "--limit", "25"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.archive_service", archive_service):
        main()

    session_factory.assert_called_once_with()
    archive_service.frontier_runner.reclaim_expired_ready_queue_claims.assert_called_once_with(db, limit=25)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"expired_claim_count": 1' in output
    assert '"reason": "claim_expired"' in output


def test_run_background_maintenance_daemon_force_enables_service_and_stops() -> None:
    service = MagicMock()
    service.config = SimpleNamespace(enabled=False)
    service.status_snapshot.side_effect = [
        {"enabled": True, "ready_queue_sync": {"status": "active"}},
        {"enabled": True, "ready_queue_sync": {"status": "active", "tick_count": 1}},
    ]
    service.start = AsyncMock()
    service.stop = AsyncMock()

    async def sleep_fn(seconds: float) -> None:
        assert seconds == 0

    result = run_background_maintenance_daemon(
        max_run_seconds=0,
        force_enabled=True,
        service=service,
        sleep_fn=sleep_fn,
    )

    assert service.config.enabled is True
    service.start.assert_awaited_once_with()
    service.stop.assert_awaited_once_with()
    assert result["profile"] == "background-maintenance-daemon-run-v1"
    assert result["status"] == "stopped_after_max_run_seconds"
    assert result["force_enabled"] is True
    assert result["max_run_seconds"] == 0
    assert result["initial_background_maintenance"]["ready_queue_sync"]["status"] == "active"
    assert result["final_background_maintenance"]["ready_queue_sync"]["tick_count"] == 1
    assert "single_process_background_maintenance_daemon" in result["limitations"]
    assert "not_distributed_worker_cluster" in result["limitations"]


def test_run_background_maintenance_daemon_can_respect_disabled_config() -> None:
    service = MagicMock()
    service.config = SimpleNamespace(enabled=False)
    service.status_snapshot.return_value = {"enabled": False}
    service.start = AsyncMock()
    service.stop = AsyncMock()

    async def sleep_fn(seconds: float) -> None:
        assert seconds == 0

    result = run_background_maintenance_daemon(
        max_run_seconds=0,
        force_enabled=False,
        service=service,
        sleep_fn=sleep_fn,
    )

    assert service.config.enabled is False
    service.start.assert_awaited_once_with()
    service.stop.assert_awaited_once_with()
    assert result["force_enabled"] is False
    assert result["final_background_maintenance"]["enabled"] is False


def test_main_background_maintenance_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "background-maintenance-daemon-run-v1",
        "status": "stopped_after_max_run_seconds",
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "background-maintenance-daemon", "--max-run-seconds", "0"],
    ), patch("webarchiver.main.run_background_maintenance_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(max_run_seconds=0.0, force_enabled=True)
    assert json.loads(capsys.readouterr().out) == payload


def test_run_frontier_worker_daemon_acquires_lease_and_ticks_until_max_ticks() -> None:
    runner = MagicMock()
    acquired_at = datetime(2026, 5, 23, 10, 0, tzinfo=UTC)
    runner.acquire_frontier_worker_lease.return_value = SimpleNamespace(
        id=7,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=9,
        lease_generation=4,
        status="active",
        acquired_at=acquired_at,
        renewed_at=acquired_at,
        expires_at=acquired_at,
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        transition_count=1,
        worker_set_hash="workers-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
        created_at=acquired_at,
        updated_at=acquired_at,
    )
    runner.frontier_worker_tick.side_effect = [
        {"status": "ran", "lease_token": "secret-token"},
        {"status": "no_claimable_ready_queue_item"},
    ]
    sessions = [MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_frontier_worker_daemon(
        worker_id=" worker-a ",
        shard_id=3,
        crawl_job_id=30,
        tick_interval_seconds=0.5,
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        host_partition_id=9,
        worker_set_hash="workers-hash",
        max_ticks=2,
        runner=runner,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    runner.acquire_frontier_worker_lease.assert_called_once_with(
        sessions[0],
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=9,
        worker_set_hash="workers-hash",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )
    assert runner.frontier_worker_tick.call_count == 2
    runner.frontier_worker_tick.assert_any_call(
        sessions[1],
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    runner.frontier_worker_tick.assert_any_call(
        sessions[2],
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "frontier-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "worker-a"
    assert result["worker_lease_generation"] == 4
    assert result["tick_count"] == 2
    assert result["tick_status_counts"] == {"ran": 1, "no_claimable_ready_queue_item": 1}
    assert result["acquired_worker_lease"]["lease_generation"] == 4
    assert "single_process_worker_daemon" in result["limitations"]
    assert "not_distributed_worker_cluster" in result["limitations"]


def test_run_frontier_worker_daemon_can_reuse_existing_generation_without_acquire() -> None:
    runner = MagicMock()
    runner.frontier_worker_tick.return_value = {"status": "no_claimable_ready_queue_item"}
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    result = run_frontier_worker_daemon(
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=5,
        max_ticks=1,
        runner=runner,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    runner.acquire_frontier_worker_lease.assert_not_called()
    runner.frontier_worker_tick.assert_called_once_with(
        session,
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=5,
        crawl_job_id=None,
    )
    assert result["worker_lease_generation"] == 5
    assert result["acquired_worker_lease"] is None


def test_main_frontier_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "frontier-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-worker-daemon",
            "--worker-id",
            "worker-a",
            "--shard-id",
            "3",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_frontier_worker_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="worker-a",
        shard_id=3,
        crawl_job_id=None,
        tick_interval_seconds=1.0,
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        worker_lease_generation=None,
        host_partition_id=None,
        worker_set_hash=None,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_generated_site_crawler_schedule_worker_daemon_ticks_until_max_ticks() -> None:
    service = MagicMock()
    service.schedule_worker_tick.side_effect = [
        {
            "profile": "generated-site-crawler-schedule-worker-tick-v1",
            "tick_result": "claimed",
            "plan_status": "ready",
            "claim_token": "secret-claim-token",
        },
        {
            "profile": "generated-site-crawler-schedule-worker-tick-v1",
            "tick_result": "no_pending_site_crawler_schedule_request",
            "plan_status": "idle",
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id=" site-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.schedule_worker_tick.call_count == 2
    service.schedule_worker_tick.assert_any_call(
        sessions[0],
        worker_id="site-worker-a",
        visibility_timeout_seconds=120,
    )
    service.schedule_worker_tick.assert_any_call(
        sessions[1],
        worker_id="site-worker-a",
        visibility_timeout_seconds=120,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-schedule-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "site-worker-a"
    assert result["tick_count"] == 2
    assert result["tick_result_counts"] == {
        "claimed": 1,
        "no_pending_site_crawler_schedule_request": 1,
    }
    assert result["plan_status_counts"] == {"ready": 1, "idle": 1}
    assert result["execution_policy"]["launch_crawler"] is False
    assert "single_process_generated_site_crawler_schedule_worker_daemon" in result["limitations"]
    assert "not_crawler_execution" in result["limitations"]
    assert "secret-claim-token" not in str(result)


def test_run_generated_site_crawler_selector_drift_repair_planner_daemon_completes_plan_only() -> None:
    claim_service = MagicMock()
    repair_service = MagicMock()
    claim_service.claim_next_generated_crawler_automation_request.side_effect = [
        {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1",
            "claim_next_result": "claimed",
            "request_id": 801,
            "worker_id": "repair-worker-a",
            "automation_kind_filter": "repair",
            "automation_status_filter": "selector_drift_repair_candidate",
            "claim_token": "secret-repair-claim-token",
        },
        {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1",
            "claim_next_result": "no_pending_request",
            "request_id": None,
            "automation_kind_filter": "repair",
            "automation_status_filter": "selector_drift_repair_candidate",
            "claim_token": None,
        },
    ]
    repair_service.process_claimed_selector_drift_repair_request.return_value = {
        "profile": "generated-site-crawler-selector-drift-repair-request-process-claimed-v1",
        "process_result": "completed_plan_only",
        "request_id": 801,
        "repair_plan": {"profile": "generated-site-crawler-selector-drift-repair-plan-v1"},
    }
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_selector_drift_repair_planner_daemon(
        worker_id=" repair-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        max_ticks=2,
        claim_service=claim_service,
        repair_service=repair_service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert claim_service.claim_next_generated_crawler_automation_request.call_count == 2
    claim_service.claim_next_generated_crawler_automation_request.assert_any_call(
        sessions[0],
        worker_id="repair-worker-a",
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        visibility_timeout_seconds=120,
    )
    repair_service.process_claimed_selector_drift_repair_request.assert_called_once_with(
        sessions[0],
        request_id=801,
        worker_id="repair-worker-a",
        claim_token="secret-repair-claim-token",
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-selector-drift-repair-planner-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["tick_count"] == 2
    assert result["claim_result_counts"] == {"claimed": 1, "no_pending_request": 1}
    assert result["process_result_counts"] == {"completed_plan_only": 1}
    assert result["completed_plan_count_total"] == 1
    assert result["execution_policy"]["automation_status_filter"] == "selector_drift_repair_candidate"
    assert result["execution_policy"]["plan_only"] is True
    assert "secret-repair-claim-token" not in str(result)


def test_run_generated_prompt_model_offline_replay_worker_daemon_ticks_without_claim_token() -> None:
    service = MagicMock()
    service.prompt_model_offline_replay_worker_tick.side_effect = [
        {
            "profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1",
            "worker_tick_result": "metadata_replay_passed",
            "claim_result": {"claim_next_result": "claimed", "claim_token_hash_prefix": "abc123"},
            "process_result": {
                "process_result": "metadata_replay_passed",
                "execution_policy": {"result_ledger_write": True},
                "completion_record": {"completion_result": "completed"},
            },
            "claim_token_returned": False,
        },
        {
            "profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1",
            "worker_tick_result": "no_pending_work_item",
            "claim_result": {"claim_next_result": "no_pending_work_item"},
            "process_result": None,
            "claim_token_returned": False,
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_prompt_model_offline_replay_worker_daemon(
        worker_id=" offline-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        min_pass_rate=0.9,
        complete=True,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.prompt_model_offline_replay_worker_tick.call_count == 2
    service.prompt_model_offline_replay_worker_tick.assert_any_call(
        sessions[0],
        worker_id="offline-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
        min_pass_rate=0.9,
    )
    service.prompt_model_offline_replay_worker_tick.assert_any_call(
        sessions[1],
        worker_id="offline-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
        min_pass_rate=0.9,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-prompt-model-offline-replay-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["claimed_work_item_count_total"] == 1
    assert result["processed_work_item_count_total"] == 1
    assert result["result_ledger_write_count_total"] == 1
    assert result["completed_work_item_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "metadata_replay_passed": 1,
        "no_pending_work_item": 1,
    }
    assert result["execution_policy"]["raw_claim_token_returned"] is False
    assert "single_process_generated_prompt_model_offline_replay_worker_daemon" in result["limitations"]
    assert "not_true_holdout_replay_executor" in result["limitations"]
    assert "claim-token" not in str(result)


def test_run_generated_learning_snapshot_export_worker_daemon_ticks_without_claim_token() -> None:
    service = MagicMock()
    service.learning_snapshot_export_worker_tick.side_effect = [
        {
            "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1",
            "worker_tick_result": "metadata_export_completed",
            "claim_result": {"claim_next_result": "claimed", "claim_token_hash_prefix": "abc123"},
            "process_result": {
                "process_result": "metadata_export_completed",
                "result_record": {"record_result": "recorded"},
                "completion_record": {"completion_result": "completed"},
            },
            "claim_token_returned": False,
        },
        {
            "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1",
            "worker_tick_result": "no_pending_work_item",
            "claim_result": {"claim_next_result": "no_pending_work_item"},
            "process_result": None,
            "claim_token_returned": False,
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_learning_snapshot_export_worker_daemon(
        worker_id=" snapshot-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        complete=True,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.learning_snapshot_export_worker_tick.call_count == 2
    service.learning_snapshot_export_worker_tick.assert_any_call(
        sessions[0],
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
    )
    service.learning_snapshot_export_worker_tick.assert_any_call(
        sessions[1],
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-learning-snapshot-export-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["claimed_work_item_count_total"] == 1
    assert result["processed_work_item_count_total"] == 1
    assert result["result_ledger_write_count_total"] == 1
    assert result["completed_work_item_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "metadata_export_completed": 1,
        "no_pending_work_item": 1,
    }
    assert result["execution_policy"]["raw_claim_token_returned"] is False
    assert "single_process_generated_learning_snapshot_export_worker_daemon" in result["limitations"]
    assert "not_snapshot_writer" in result["limitations"]
    assert "claim-token" not in str(result)


def test_run_generated_site_crawler_frontier_payload_extraction_writer_daemon_ticks() -> None:
    service = MagicMock()
    service.write_next_frontier_payload_candidate.side_effect = [
        {
            "profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1",
            "execution_status": "payload_writer_called",
            "payload_written": True,
            "payload_bytes_read": True,
            "payload_writer_result": {"storage_decision": "stored"},
            "idempotency_key": "secret-idempotency-key",
        },
        {
            "profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1",
            "execution_status": "idle_no_ready_candidate",
            "payload_written": False,
            "payload_bytes_read": False,
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
        crawler_id=41,
        worker_id=" payload-worker-a ",
        tick_interval_seconds=0.25,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        worker_lease_enabled=False,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.write_next_frontier_payload_candidate.call_count == 2
    service.write_next_frontier_payload_candidate.assert_any_call(
        sessions[0],
        crawler_id=41,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
    )
    service.write_next_frontier_payload_candidate.assert_any_call(
        sessions[1],
        crawler_id=41,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "payload-worker-a"
    assert result["site_crawler_id"] == 41
    assert result["tick_count"] == 2
    assert result["execution_status_counts"] == {
        "idle_no_ready_candidate": 1,
        "payload_writer_called": 1,
    }
    assert result["writer_storage_decision_counts"] == {"stored": 1}
    assert result["payload_written_count_total"] == 1
    assert result["payload_bytes_read_count_total"] == 1
    assert result["execution_policy"]["writes_payload"] is True
    assert "single_process_generated_site_crawler_frontier_payload_extraction_writer_daemon" in result["limitations"]
    assert "not_candidate_claim" in result["limitations"]
    assert "secret-idempotency-key" not in str(result)


def test_run_generated_site_crawler_frontier_payload_extraction_writer_daemon_uses_work_items() -> None:
    service = MagicMock()
    service.claim_next_payload_extraction_work_item.side_effect = [
        {
            "profile": "generated-site-crawler-payload-extraction-work-item-claim-next-v1",
            "claim_next_result": "claimed",
            "claim_token": "secret-claim-token",
            "work_item": {"work_item_id": 801, "site_crawler_id": 41},
        },
        {
            "profile": "generated-site-crawler-payload-extraction-work-item-claim-next-v1",
            "claim_next_result": "no_ready_work_item",
        },
    ]
    service.process_claimed_payload_extraction_work_item.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-process-claimed-v1",
        "process_result": "completed",
        "payload_written": True,
        "payload_bytes_read": True,
        "extraction_result": {
            "execution_status": "payload_writer_called",
            "payload_written": True,
            "payload_bytes_read": True,
            "payload_writer_result": {"storage_decision": "stored"},
        },
        "completion": {"completion_result": "completed"},
    }
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
        crawler_id=41,
        worker_id=" payload-worker-a ",
        tick_interval_seconds=0.25,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        use_work_items=True,
        worker_lease_enabled=False,
        visibility_timeout_seconds=120,
        retry_delay_seconds=30,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.claim_next_payload_extraction_work_item.call_count == 2
    service.claim_next_payload_extraction_work_item.assert_any_call(
        sessions[0],
        worker_id="payload-worker-a",
        crawler_id=41,
        visibility_timeout_seconds=120,
    )
    service.claim_next_payload_extraction_work_item.assert_any_call(
        sessions[1],
        worker_id="payload-worker-a",
        crawler_id=41,
        visibility_timeout_seconds=120,
    )
    service.process_claimed_payload_extraction_work_item.assert_called_once_with(
        sessions[0],
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="secret-claim-token",
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        retry_delay_seconds=30,
    )
    service.write_next_frontier_payload_candidate.assert_not_called()
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1"
    assert result["use_work_items"] is True
    assert result["visibility_timeout_seconds"] == 120
    assert result["retry_delay_seconds"] == 30
    assert result["execution_status_counts"] == {
        "completed": 1,
        "no_ready_work_item": 1,
    }
    assert result["writer_storage_decision_counts"] == {"stored": 1}
    assert result["payload_written_count_total"] == 1
    assert result["payload_bytes_read_count_total"] == 1
    assert result["work_item_claimed_count_total"] == 1
    assert result["work_item_completed_count_total"] == 1
    assert result["work_item_retried_count_total"] == 0
    assert result["execution_policy"]["consumes_payload_extraction_work_items"] is True
    assert "uses_payload_extraction_work_item_claim" in result["limitations"]
    assert "secret-claim-token" not in str(result)


def test_run_generated_site_crawler_frontier_payload_extraction_writer_daemon_manages_worker_lease() -> None:
    service = MagicMock()
    service.acquire_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-acquire-v1",
        "lease_result": "acquired",
        "lease_generation": 7,
        "worker_id_hash_prefix": "worker-hash-a",
        "raw_worker_identity_returned": False,
    }
    service.renew_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-renewal-v1",
        "renewal_result": "renewed",
        "lease_generation": 7,
        "worker_id_hash_prefix": "worker-hash-a",
        "raw_worker_identity_returned": False,
    }
    service.release_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-release-v1",
        "release_result": "released",
        "lease_generation": 7,
        "worker_id_hash_prefix": "worker-hash-a",
        "raw_worker_identity_returned": False,
    }
    service.write_next_frontier_payload_candidate.return_value = {
        "profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1",
        "execution_status": "idle_no_ready_candidate",
        "payload_written": False,
        "payload_bytes_read": False,
    }
    sessions = [MagicMock(), MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
        crawler_id=41,
        worker_id=" payload-worker-a ",
        worker_group=" primary ",
        worker_lease_duration_seconds=60,
        worker_heartbeat_interval_seconds=15,
        tick_interval_seconds=0.25,
        max_ticks=1,
        service=service,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    service.acquire_payload_extraction_worker_lease.assert_called_once_with(
        sessions[0],
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )
    service.renew_payload_extraction_worker_lease.assert_called_once_with(
        sessions[1],
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    service.write_next_frontier_payload_candidate.assert_called_once_with(
        sessions[2],
        crawler_id=41,
        limit=100,
        max_source_bytes=262_144,
        max_text_chars=20_000,
        apply=False,
    )
    service.release_payload_extraction_worker_lease.assert_called_once_with(
        sessions[3],
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    assert result["worker_group"] == "primary"
    assert result["worker_lease_enabled"] is True
    assert result["worker_lease_generation"] == 7
    assert result["worker_lease_acquire_count_total"] == 1
    assert result["worker_lease_renewal_count_total"] == 1
    assert result["worker_lease_release_count_total"] == 1
    assert result["execution_policy"]["worker_lease_renewal_before_tick"] is True
    assert result["execution_policy"]["worker_lease_does_not_replace_work_item_claim"] is True
    assert "generated_site_crawler_payload_extraction_worker_lease_liveness_only" in result["limitations"]
    assert "payload-worker-a" not in str(result["last_worker_lease_event"])


def test_main_generated_site_crawler_payload_extraction_work_item_heartbeat_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.heartbeat_payload_extraction_work_item.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-heartbeat-v1",
        "heartbeat_result": "recorded",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-extraction-work-item-heartbeat",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--worker-stage",
            "reading_source",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        main()

    session_factory.assert_called_once_with()
    service.heartbeat_payload_extraction_work_item.assert_called_once_with(
        session,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="claim-token-a",
        worker_stage="reading_source",
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == service.heartbeat_payload_extraction_work_item.return_value


def test_main_generated_site_crawler_payload_extraction_work_item_renew_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.renew_payload_extraction_work_item_claim.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-claim-renewal-v1",
        "renewal_result": "renewed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-extraction-work-item-renew",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--visibility-timeout-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        main()

    session_factory.assert_called_once_with()
    service.renew_payload_extraction_work_item_claim.assert_called_once_with(
        session,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="claim-token-a",
        visibility_timeout_seconds=120,
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == service.renew_payload_extraction_work_item_claim.return_value


def test_main_generated_site_crawler_payload_extraction_work_item_liveness_profile_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.payload_extraction_work_item_liveness_profile.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-liveness-profile-v1",
        "claimed_work_item_scan_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-extraction-work-item-liveness-profile",
            "--heartbeat-stale-after-seconds",
            "90",
            "--limit",
            "25",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        main()

    session_factory.assert_called_once_with()
    service.payload_extraction_work_item_liveness_profile.assert_called_once_with(
        session,
        heartbeat_stale_after_seconds=90,
        limit=25,
    )
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == service.payload_extraction_work_item_liveness_profile.return_value


def test_main_generated_site_crawler_payload_extraction_worker_lease_commands_print_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.acquire_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-acquire-v1",
        "lease_result": "acquired",
    }
    service.renew_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-renewal-v1",
        "renewal_result": "renewed",
    }
    service.release_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-release-v1",
        "release_result": "released",
    }
    service.expire_stale_payload_extraction_worker_leases.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1",
        "expired_worker_lease_count": 1,
    }
    service.payload_extraction_worker_lease_liveness_profile.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1",
        "sample_coverage": {"sampled_worker_lease_count": 1},
    }
    service.payload_extraction_worker_fleet_profile.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-fleet-profile-v1",
        "readiness_status": "warning",
    }

    commands = [
        [
            "generated-site-crawler-payload-extraction-worker-lease-acquire",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-duration-seconds",
            "60",
            "--heartbeat-interval-seconds",
            "15",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-renew",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-release",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-expire-stale",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-liveness-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-fleet-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
            "--heartbeat-stale-after-seconds",
            "90",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
        ],
    ]

    with patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        for command in commands:
            with patch.object(sys, "argv", ["webarchiver", *command]):
                main()

    service.acquire_payload_extraction_worker_lease.assert_called_once_with(
        session,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )
    service.renew_payload_extraction_worker_lease.assert_called_once_with(
        session,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
    )
    service.release_payload_extraction_worker_lease.assert_called_once_with(
        session,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
    )
    service.expire_stale_payload_extraction_worker_leases.assert_called_once_with(
        session,
        limit=25,
        worker_group="primary",
    )
    service.payload_extraction_worker_lease_liveness_profile.assert_called_once_with(
        session,
        limit=25,
        worker_group="primary",
    )
    service.payload_extraction_worker_fleet_profile.assert_called_once_with(
        session,
        limit=25,
        worker_group="primary",
        heartbeat_stale_after_seconds=90,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
    )
    assert session_factory.call_count == 6
    assert session.commit.call_count == 4
    session.rollback.assert_not_called()
    assert session.close.call_count == 6
    output_lines = capsys.readouterr().out.strip().splitlines()
    assert len([line for line in output_lines if line.strip().startswith('"profile"')]) == 6


def test_run_generated_site_crawler_schedule_worker_daemon_completes_blocked_plan() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "blocked",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "blockers": ["missing_single_payload_contract"],
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "failed",
        "completion_status": "failed",
        "claim_token_hash_prefix": "abc123",
    }
    session = MagicMock()

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        complete_blocked_plan=True,
        service=service,
        completion_service=completion_service,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    completion_service.complete_generated_crawler_automation_request.assert_called_once_with(
        session,
        request_id=77,
        worker_id="site-worker-a",
        claim_token="secret-claim-token",
        completion_status="failed",
        completion_summary={
            "profile": "generated-site-crawler-schedule-blocked-plan-completion-summary-v1",
            "completion_reason": "blocked_execution_plan",
            "blockers": ["missing_single_payload_contract"],
            "launch_crawler": False,
            "writes_payload": False,
            "advances_cursor": False,
        },
    )
    assert result["blocked_plan_completion_count_total"] == 1
    assert result["completion_result_counts"] == {"failed": 1}
    assert result["execution_policy"]["completes_request"] is True
    assert result["execution_policy"]["complete_blocked_plan_only"] is True
    service.advance_schedule_cursor_from_request.assert_not_called()
    assert "claim_plan_and_limited_completion_only" in result["limitations"]
    assert "blocked_plan_completion_only" in result["limitations"]
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)


def test_run_generated_site_crawler_schedule_worker_daemon_launches_ready_plan_crawl_job() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "ready",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "execution_plan": {
            "site_crawler_id": 12,
            "topic_objective": {"topic": "climate", "objective": "find climate pages"},
            "schedule": {"interval_hours": 24},
        },
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "completed",
        "completion_status": "completed",
        "claim_token_hash_prefix": "abc123",
    }
    frontier_runner = MagicMock()
    crawl_job = MagicMock()
    crawl_job.id = 55
    crawl_job.name = "generated-site-crawler-12-request-77"
    frontier_runner.create_crawl_job.return_value = crawl_job
    crawler = MagicMock()
    crawler.seed_urls_json = ["https://example.test/start", "https://example.test/updates"]
    session = MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = crawler

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        launch_ready_plan_crawl_job=True,
        service=service,
        completion_service=completion_service,
        frontier_runner=frontier_runner,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    frontier_runner.create_crawl_job.assert_called_once_with(
        session,
        name="generated-site-crawler-12-request-77",
        topic="climate",
        objective="find climate pages",
        seed_urls=["https://example.test/start", "https://example.test/updates"],
        policy_snapshot={
            "profile": "generated-site-crawler-frontier-crawl-job-policy-snapshot-v1",
            "source": "generated_site_crawler_schedule_worker_daemon",
            "site_crawler_id": 12,
            "schedule_request_id": 77,
            "schedule": {"interval_hours": 24},
            "raw_seed_urls_returned": False,
        },
    )
    completion_service.complete_generated_crawler_automation_request.assert_called_once_with(
        session,
        request_id=77,
        worker_id="site-worker-a",
        claim_token="secret-claim-token",
        completion_status="completed",
        completion_summary={
            "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
            "completion_reason": "frontier_crawl_job_created",
            "site_crawler_id": 12,
            "crawl_job_id": 55,
            "seed_url_count": 2,
            "launch_crawler": False,
            "frontier_job_created": True,
            "frontier_seed_urls_enqueued": False,
            "writes_payload": False,
            "advances_cursor": False,
            "raw_seed_urls_returned": False,
        },
    )
    assert result["ready_plan_crawl_job_count_total"] == 1
    assert result["completion_result_counts"] == {"completed": 1}
    assert result["ready_plan_seed_enqueue_count_total"] == 0
    assert result["execution_policy"]["launch_ready_plan_crawl_job"] is True
    assert result["execution_policy"]["enqueue_ready_plan_seeds"] is False
    assert result["execution_policy"]["ready_plan_completion_after_frontier_job_created"] is True
    assert "frontier_crawl_job_launch_only" in result["limitations"]
    assert "not_frontier_worker_execution" in result["limitations"]
    result_json = json.dumps(result, sort_keys=True)
    assert "secret-claim-token" not in result_json
    assert "https://example.test/start" not in result_json


def test_run_generated_site_crawler_schedule_worker_daemon_enqueues_ready_plan_seeds() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "ready",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "execution_plan": {
            "site_crawler_id": 12,
            "topic_objective": {"topic": "climate", "objective": "find climate pages"},
            "schedule": {"interval_hours": 24},
        },
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "completed",
        "completion_status": "completed",
        "claim_token_hash_prefix": "abc123",
    }
    frontier_runner = MagicMock()
    crawl_job = MagicMock()
    crawl_job.id = 55
    crawl_job.name = "generated-site-crawler-12-request-77"
    frontier_runner.create_crawl_job.return_value = crawl_job
    frontier_runner.enqueue_crawl_job_seed_urls.return_value = {
        "profile": "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1",
        "crawl_job_id": 55,
        "enqueued_seed_url_count": 2,
        "raw_seed_urls_returned": False,
    }
    crawler = MagicMock()
    crawler.seed_urls_json = ["https://example.test/start", "https://example.test/updates"]
    session = MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = crawler

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        launch_ready_plan_crawl_job=True,
        enqueue_ready_plan_seeds=True,
        service=service,
        completion_service=completion_service,
        frontier_runner=frontier_runner,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    frontier_runner.enqueue_crawl_job_seed_urls.assert_called_once_with(
        session,
        crawl_job_id=55,
        seed_urls=["https://example.test/start", "https://example.test/updates"],
    )
    completion_service.complete_generated_crawler_automation_request.assert_called_once()
    completion_summary = completion_service.complete_generated_crawler_automation_request.call_args.kwargs[
        "completion_summary"
    ]
    assert completion_summary["frontier_seed_urls_enqueued"] is True
    assert result["ready_plan_seed_enqueue_count_total"] == 2
    assert result["seed_enqueue_result_counts"] == {
        "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1": 1,
    }
    assert result["execution_policy"]["enqueue_ready_plan_seeds"] is True
    assert "frontier_seed_url_enqueue_only" in result["limitations"]
    assert "ready_queue_materialization_only" in result["limitations"]
    result_json = json.dumps(result, sort_keys=True)
    assert "secret-claim-token" not in result_json
    assert "https://example.test/start" not in result_json


def test_run_generated_site_crawler_schedule_worker_daemon_advances_cursor_after_terminal_completion() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "blocked",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "blockers": ["missing_single_payload_contract"],
    }
    service.advance_schedule_cursor_from_request.return_value = {
        "profile": "generated-site-crawler-schedule-cursor-advancement-v1",
        "request_id": 77,
        "advancement_status": "advanced",
        "next_due_at": "2026-05-24T10:00:00+00:00",
        "raw_urls_returned": False,
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "failed",
        "completion_status": "failed",
        "claim_token_hash_prefix": "abc123",
    }
    session = MagicMock()

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        complete_blocked_plan=True,
        advance_terminal_cursor=True,
        service=service,
        completion_service=completion_service,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    service.advance_schedule_cursor_from_request.assert_called_once_with(
        session,
        request_id=77,
    )
    assert result["schedule_cursor_advancement_count_total"] == 1
    assert result["schedule_cursor_advancement_status_counts"] == {"advanced": 1}
    assert result["execution_policy"]["advance_terminal_cursor"] is True
    assert result["execution_policy"]["advances_cursor"] is True
    assert "cursor_advancement_gate_only" in result["limitations"]
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)


def test_main_generated_site_crawler_schedule_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-site-crawler-schedule-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-schedule-worker-daemon",
            "--worker-id",
            "site-worker-a",
            "--tick-interval-seconds",
            "0.25",
            "--visibility-timeout-seconds",
            "120",
            "--max-ticks",
            "1",
            "--complete-blocked-plan",
            "--launch-ready-plan-crawl-job",
            "--enqueue-ready-plan-seeds",
            "--advance-terminal-cursor",
        ],
    ), patch(
        "webarchiver.main.run_generated_site_crawler_schedule_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="site-worker-a",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        max_ticks=1,
        complete_blocked_plan=True,
        launch_ready_plan_crawl_job=True,
        enqueue_ready_plan_seeds=True,
        advance_terminal_cursor=True,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_site_crawler_selector_drift_repair_planner_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-site-crawler-selector-drift-repair-planner-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-selector-drift-repair-planner-daemon",
            "--worker-id",
            "repair-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_site_crawler_selector_drift_repair_planner_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="repair-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_prompt_model_offline_replay_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-prompt-model-offline-replay-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-prompt-model-offline-replay-worker-daemon",
            "--worker-id",
            "offline-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--min-pass-rate",
            "0.9",
            "--no-complete",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_prompt_model_offline_replay_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="offline-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        min_pass_rate=0.9,
        complete=False,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_learning_snapshot_export_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-learning-snapshot-export-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-learning-snapshot-export-worker-daemon",
            "--worker-id",
            "snapshot-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--no-complete",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_learning_snapshot_export_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="snapshot-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        complete=False,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload
