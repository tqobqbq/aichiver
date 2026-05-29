from __future__ import annotations

from datetime import UTC, datetime
import json
import sys
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from webarchiver.main import build_parser, main, run_background_maintenance_daemon, run_frontier_worker_daemon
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






































