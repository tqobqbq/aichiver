from __future__ import annotations

from datetime import UTC, datetime
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.main import build_parser, main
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


def test_parser_includes_storage_audit_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--prefix", "get-artifacts/", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.delete is False
    assert args.reference_profile is False


def test_parser_includes_storage_reference_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--reference-profile", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.reference_profile is True
    assert args.delete is False
    assert args.limit == 5


def test_parser_includes_storage_missing_reference_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--missing-reference-profile", "--prefix", "get-artifacts/", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.missing_reference_profile is True
    assert args.prefix == "get-artifacts/"
    assert args.delete is False
    assert args.limit == 5


def test_parser_includes_storage_backend_capability_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--backend-capability-profile"])

    assert args.command == "storage-audit"
    assert args.backend_capability_profile is True
    assert args.delete is False


def test_parser_includes_storage_ocfl_lifecycle_plan_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--ocfl-lifecycle-plan",
            "--expected-payload-object-count",
            "1000000000",
            "--average-payload-bytes",
            "65536",
            "--inventory-segment-object-count",
            "1000000",
            "--average-inventory-entry-bytes",
            "192",
            "--shard-count",
            "1024",
        ]
    )

    assert args.command == "storage-audit"
    assert args.ocfl_lifecycle_plan is True
    assert args.expected_payload_object_count == 1_000_000_000
    assert args.average_payload_bytes == 65_536
    assert args.inventory_segment_object_count == 1_000_000
    assert args.average_inventory_entry_bytes == 192
    assert args.shard_count == 1024
    assert args.delete is False


def test_parser_includes_storage_deletion_plan_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--deletion-plan",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "5",
            "--min-age-seconds",
            "86400",
        ]
    )

    assert args.command == "storage-audit"
    assert args.deletion_plan is True
    assert args.reference_profile is False
    assert args.delete is False
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.min_age_seconds == 86_400


def test_parser_includes_storage_deletion_plan_page_cursor() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--deletion-plan",
            "--page",
            "--cursor",
            "cursor-1",
            "--limit",
            "50",
        ]
    )

    assert args.command == "storage-audit"
    assert args.deletion_plan is True
    assert args.page is True
    assert args.cursor == "cursor-1"
    assert args.limit == 50


def test_parser_includes_storage_approve_plan_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--approve-plan",
            "/tmp/deletion-plan.json",
            "--approved-by",
            "alice",
            "--approval-note",
            "ticket 42",
        ]
    )

    assert args.command == "storage-audit"
    assert args.approve_plan == "/tmp/deletion-plan.json"
    assert args.approved_by == "alice"
    assert args.approval_note == "ticket 42"


def test_parser_includes_storage_approval_status_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--approval-status",
            "artifact-delete-plan:abc123",
        ]
    )

    assert args.command == "storage-audit"
    assert args.approval_status == "artifact-delete-plan:abc123"
    assert args.delete is False


def test_parser_includes_storage_approval_status_current_plan_file() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--approval-status",
            "artifact-delete-plan:abc123",
            "--approval-status-plan",
            "/tmp/deletion-plan.json",
        ]
    )

    assert args.command == "storage-audit"
    assert args.approval_status == "artifact-delete-plan:abc123"
    assert args.approval_status_plan == "/tmp/deletion-plan.json"


def test_parser_includes_storage_delete_approval_gate() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--delete",
            "--require-approved-plan-id",
            "artifact-delete-plan:abc123",
        ]
    )

    assert args.command == "storage-audit"
    assert args.delete is True
    assert args.require_approved_plan_id == "artifact-delete-plan:abc123"


def test_parser_includes_storage_approved_plan_page_delete() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--delete",
            "--approved-plan-page",
            "/tmp/page-plan.json",
        ]
    )

    assert args.command == "storage-audit"
    assert args.delete is True
    assert args.approved_plan_page == "/tmp/page-plan.json"


def test_parser_includes_search_reindex_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["search-reindex", "--limit", "25"])

    assert args.command == "search-reindex"
    assert args.limit == 25


def test_parser_includes_frontier_expire_leases_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["frontier-expire-leases", "--limit", "25"])

    assert args.command == "frontier-expire-leases"
    assert args.limit == 25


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


def test_main_storage_audit_delete_calls_cleanup(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"mode": "delete", "deleted_count": 1, "deleted_keys": ["tmp/orphan.bin"]}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--delete",
            "--limit",
            "2",
            "--min-age-seconds",
            "86400",
            "--require-approved-plan-id",
            "artifact-delete-plan:abc123",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.cleanup_orphan_artifacts", return_value=report) as cleanup_storage:
        main()

    session_factory.assert_called_once_with()
    cleanup_storage.assert_called_once_with(
        db,
        prefix=None,
        limit=2,
        min_age_seconds=86_400,
        required_approved_plan_id="artifact-delete-plan:abc123",
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"mode": "delete"' in output
    assert '"deleted_count": 1' in output


def test_main_storage_audit_delete_approved_plan_page_reads_plan_and_uses_page_delete(tmp_path, capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-page-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
    }
    plan_path = tmp_path / "page-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report = {"profile": "content-addressed-artifact-deletion-plan-page-delete-v1", "deleted_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--delete",
            "--approved-plan-page",
            str(plan_path),
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.cleanup_orphan_artifacts_for_deletion_plan_page",
        return_value=report,
    ) as cleanup_page:
        main()

    cleanup_page.assert_called_once_with(db, plan)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-plan-page-delete-v1"' in output
    assert '"deleted_count": 1' in output


def test_main_storage_audit_reference_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "content-addressed-artifact-reference-profile-v1", "multi_reference_key_count": 1}

    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--reference-profile", "--limit", "5"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_reference_profile", return_value=report) as reference_profile:
        main()

    session_factory.assert_called_once_with()
    reference_profile.assert_called_once_with(db, limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-reference-profile-v1"' in output
    assert '"multi_reference_key_count": 1' in output


def test_main_storage_audit_missing_reference_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
        "missing_storage_key_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--missing-reference-profile", "--prefix", "get-artifacts/", "--limit", "5"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_missing_reference_profile", return_value=report) as missing_profile:
        main()

    session_factory.assert_called_once_with()
    missing_profile.assert_called_once_with(db, prefix="get-artifacts/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1"' in output
    assert '"missing_storage_key_count": 1' in output


def test_main_storage_audit_immutable_write_policy_audit_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "content-addressed-artifact-immutable-write-policy-audit-v1",
        "digest_path_mismatch_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--immutable-write-policy-audit", "--prefix", "get-artifacts/", "--limit", "5"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.artifact_storage_immutable_write_policy_audit",
        return_value=report,
    ) as immutable_audit:
        main()

    session_factory.assert_called_once_with()
    immutable_audit.assert_called_once_with(db, prefix="get-artifacts/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-immutable-write-policy-audit-v1"' in output
    assert '"digest_path_mismatch_count": 1' in output


def test_main_storage_audit_immutable_write_policy_audit_page_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "content-addressed-artifact-immutable-write-policy-audit-page-v1",
        "next_cursor": "cursor-2",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--immutable-write-policy-audit",
            "--page",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "5",
            "--cursor",
            "cursor-1",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.artifact_storage_immutable_write_policy_audit_page",
        return_value=report,
    ) as immutable_audit_page:
        main()

    session_factory.assert_called_once_with()
    immutable_audit_page.assert_called_once_with(db, prefix="get-artifacts/", limit=5, cursor="cursor-1")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-immutable-write-policy-audit-page-v1"' in output
    assert '"next_cursor": "cursor-2"' in output


def test_main_storage_audit_inventory_audit_plan_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1",
        "estimated_objects_per_shard": 976_563,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--inventory-audit-plan",
            "--expected-object-count",
            "1000000000",
            "--average-key-bytes",
            "96",
            "--inventory-frequency",
            "daily",
            "--shard-count",
            "1024",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_inventory_audit_plan", return_value=report) as inventory_plan:
        main()

    session_factory.assert_called_once_with()
    inventory_plan.assert_called_once_with(
        expected_object_count=1_000_000_000,
        average_key_bytes=96,
        inventory_frequency="daily",
        shard_count=1024,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1"' in output
    assert '"estimated_objects_per_shard": 976563' in output


def test_main_storage_audit_ocfl_lifecycle_plan_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1",
        "estimated_inventory_segment_count": 1000,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--ocfl-lifecycle-plan",
            "--expected-payload-object-count",
            "1000000000",
            "--average-payload-bytes",
            "65536",
            "--inventory-segment-object-count",
            "1000000",
            "--average-inventory-entry-bytes",
            "192",
            "--shard-count",
            "1024",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_ocfl_lifecycle_plan", return_value=report) as lifecycle_plan:
        main()

    session_factory.assert_called_once_with()
    lifecycle_plan.assert_called_once_with(
        expected_payload_object_count=1_000_000_000,
        average_payload_bytes=65_536,
        inventory_segment_object_count=1_000_000,
        average_inventory_entry_bytes=192,
        shard_count=1024,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1"' in output
    assert '"estimated_inventory_segment_count": 1000' in output


def test_main_storage_audit_backend_capability_profile_prints_report_without_db_session(capsys) -> None:
    report = {
        "profile": "artifact-storage-backend-capability-profile-v1",
        "backend": "s3-compatible",
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--backend-capability-profile"],
    ), patch("webarchiver.main.SessionLocal") as session_factory, patch(
        "webarchiver.main.artifact_storage_backend_capability_profile",
        return_value=report,
    ) as capability_profile:
        main()

    session_factory.assert_not_called()
    capability_profile.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-backend-capability-profile-v1"' in output
    assert '"backend": "s3-compatible"' in output


def test_main_storage_audit_deletion_plan_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "content-addressed-artifact-deletion-plan-v1", "candidate_delete_count": 1}

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--deletion-plan", "--limit", "5", "--min-age-seconds", "86400"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_deletion_plan", return_value=report) as deletion_plan:
        main()

    session_factory.assert_called_once_with()
    deletion_plan.assert_called_once_with(db, prefix=None, limit=5, min_age_seconds=86_400)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-plan-v1"' in output
    assert '"candidate_delete_count": 1' in output


def test_main_storage_audit_deletion_plan_page_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "content-addressed-artifact-deletion-plan-page-v1", "next_cursor": "cursor-2"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--deletion-plan",
            "--page",
            "--cursor",
            "cursor-1",
            "--limit",
            "5",
            "--min-age-seconds",
            "86400",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_deletion_plan_page", return_value=report) as deletion_plan_page:
        main()

    session_factory.assert_called_once_with()
    deletion_plan_page.assert_called_once_with(
        db,
        prefix=None,
        limit=5,
        cursor="cursor-1",
        min_age_seconds=86_400,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-plan-page-v1"' in output
    assert '"next_cursor": "cursor-2"' in output


def test_main_storage_audit_approve_plan_reads_plan_file_and_records_approval(tmp_path, capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "plan_fingerprint": {"candidate_delete_count": 1},
        "candidate_delete_count": 1,
        "blocked_referenced_count": 0,
    }
    plan_path = tmp_path / "deletion-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report = {"profile": "content-addressed-artifact-deletion-approval-v1", "plan_id": plan["plan_id"]}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--approve-plan",
            str(plan_path),
            "--approved-by",
            "alice",
            "--approval-note",
            "ticket 42",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.approve_artifact_storage_deletion_plan",
        return_value=report,
    ) as approve_plan:
        main()

    session_factory.assert_called_once_with()
    approve_plan.assert_called_once_with(db, plan, approved_by="alice", approval_note="ticket 42")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-approval-v1"' in output
    assert '"plan_id": "artifact-delete-plan:abc123"' in output


def test_main_storage_audit_approval_status_prints_latest_decision_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "latest_decision": "approved",
        "deletion_gate_open": True,
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approval-status", "artifact-delete-plan:abc123"],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_deletion_approval_status",
        return_value=report,
    ) as approval_status:
        main()

    session_factory.assert_called_once_with()
    approval_status.assert_called_once_with(db, plan_id="artifact-delete-plan:abc123")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-approval-status-v1"' in output
    assert '"deletion_gate_open": true' in output


def test_main_storage_audit_approval_status_reads_current_plan_file(tmp_path, capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    plan = {
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "candidate_delete_keys": ["must-not-copy"],
    }
    plan_path = tmp_path / "deletion-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report = {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "current_plan_digest_matches_latest": True,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--approval-status",
            "artifact-delete-plan:abc123",
            "--approval-status-plan",
            str(plan_path),
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_deletion_approval_status",
        return_value=report,
    ) as approval_status:
        main()

    approval_status.assert_called_once_with(db, plan_id="artifact-delete-plan:abc123", current_plan=plan)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"current_plan_digest_matches_latest": true' in output


def test_main_storage_audit_reference_profile_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--reference-profile", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_immutable_write_policy_audit_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--immutable-write-policy-audit", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_immutable_write_policy_audit_rejects_reference_profile_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--immutable-write-policy-audit", "--reference-profile"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_deletion_plan_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--deletion-plan", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_ocfl_lifecycle_plan_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--ocfl-lifecycle-plan", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approve_plan_rejects_delete_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approve-plan", "/tmp/plan.json", "--approved-by", "alice", "--delete"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approval_status_rejects_delete_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approval-status", "artifact-delete-plan:abc123", "--delete"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approval_status_plan_requires_approval_status() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approval-status-plan", "/tmp/deletion-plan.json"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_require_approved_plan_rejects_non_delete_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--require-approved-plan-id", "artifact-delete-plan:abc123"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approved_plan_page_requires_delete() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--approved-plan-page", "/tmp/page-plan.json"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approved_plan_page_rejects_full_scan_approval_gate() -> None:
    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--delete",
            "--approved-plan-page",
            "/tmp/page-plan.json",
            "--require-approved-plan-id",
            "artifact-delete-plan:abc123",
        ],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_search_reindex_runs_rebuild_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"indexed_count": 3, "limit": 25}

    with patch.object(sys, "argv", ["webarchiver", "search-reindex", "--limit", "25"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.rebuild_capture_search_documents", return_value=report) as rebuild_index:
        main()

    session_factory.assert_called_once_with()
    rebuild_index.assert_called_once_with(db, limit=25)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"indexed_count": 3' in output


def test_main_frontier_expire_leases_runs_runner_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.frontier_runner.expire_stale_leases.return_value = [
        SimpleNamespace(
            id=12,
            url_id=4,
            url="https://example.com/page",
            lease_token="expired-token",
            status="expired",
            expires_at=datetime(2026, 5, 12, 9, 50, tzinfo=UTC),
            finished_at=datetime(2026, 5, 12, 10, 0, tzinfo=UTC),
            result_json={"status": "expired", "reason": "lease_expired"},
            created_at=datetime(2026, 5, 12, 9, 40, tzinfo=UTC),
        )
    ]

    with patch.object(sys, "argv", ["webarchiver", "frontier-expire-leases", "--limit", "25"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.archive_service", archive_service):
        main()

    session_factory.assert_called_once_with()
    archive_service.frontier_runner.expire_stale_leases.assert_called_once_with(db, limit=25)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"expired_count": 1' in output
    assert '"reason": "lease_expired"' in output
