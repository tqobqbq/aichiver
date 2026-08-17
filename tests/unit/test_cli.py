from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from webarchiver.cli.background import run_background_maintenance_daemon
from webarchiver.cli.parser import build_parser
from webarchiver.main import main
from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    InProcessGateBackend,
)
from webarchiver.route_packages.routing import ExecutionGateController
from webarchiver.settings import Settings


class _TestProjectDatabaseRuntime:
    def __init__(self) -> None:
        quarantine = ExecutionGateQuarantine()
        self.execution = ExecutionGateController(
            InProcessGateBackend(),
            quarantine=quarantine,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        return None


@pytest.fixture(autouse=True)
def _project_database_gate(monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.main.build_project_database_runtime",
        _TestProjectDatabaseRuntime,
    )


def test_parser_includes_bootstrap_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["bootstrap"])

    assert args.command == "bootstrap"


def test_parser_includes_ai_provider_status_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["ai-provider-status"])

    assert args.command == "ai-provider-status"


def test_parser_includes_validate_config_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["validate-config"])

    assert args.command == "validate-config"


def test_parser_includes_route_inventory_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["route-inventory", "--output", "docs/api-route-inventory.md"])

    assert args.command == "route-inventory"
    assert args.output == "docs/api-route-inventory.md"


def test_parser_includes_ai_provider_smoke_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["ai-provider-smoke"])

    assert args.command == "ai-provider-smoke"
    assert args.mode == "version"

    args = parser.parse_args(["ai-provider-smoke", "--mode", "small-prompt"])
    assert args.mode == "small-prompt"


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


def test_parser_includes_ai_response_cache_clear_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "ai-response-cache-clear",
            "--cache-dir",
            "/tmp/cache",
            "--i-understand-cache-loss",
        ]
    )

    assert args.command == "ai-response-cache-clear"
    assert args.cache_dir == "/tmp/cache"
    assert args.i_understand_cache_loss is True






def test_parser_includes_productization_gate_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["productization-gate"])

    assert args.command == "productization-gate"


def test_parser_includes_schema_drift_check_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["schema-drift-check"])

    assert args.command == "schema-drift-check"


def test_parser_includes_database_status_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["database-status"])

    assert args.command == "database-status"


def test_parser_includes_reset_local_schema_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["reset-local-schema", "--i-understand-data-loss", "--bootstrap"])

    assert args.command == "reset-local-schema"
    assert args.i_understand_data_loss is True
    assert args.bootstrap is True


def test_parser_includes_generate_secret_key_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["generate-secret-key"])

    assert args.command == "generate-secret-key"


def test_parser_includes_generate_multipart_boundary_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["generate-multipart-boundary"])

    assert args.command == "generate-multipart-boundary"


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


def test_parser_includes_storage_health_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-health", "--prefix", "get-artifacts/"])

    assert args.command == "storage-health"
    assert args.prefix == "get-artifacts/"


def test_parser_includes_site_ai_agent_preflight_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["site-ai-agent-preflight"])

    assert args.command == "site-ai-agent-preflight"


def test_parser_excludes_legacy_site_ai_commands(capsys) -> None:
    parser = build_parser()

    for command in (
        "codec-hot-path-profile",
        "script-doctor",
    ):
        try:
            parser.parse_args([command])
        except SystemExit as exc:
            assert exc.code == 2
        else:  # pragma: no cover - assertion clarity
            raise AssertionError(f"legacy command {command!r} is still registered")

    assert "invalid choice" in capsys.readouterr().err


































































def test_parser_includes_frontier_loop_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-loop",
            "--max-iterations",
            "3",
            "--progress-every",
            "1",
            "--idle-sleep-seconds",
            "0.25",
        ]
    )

    assert args.command == "frontier-loop"
    assert args.max_iterations == 3
    assert args.progress_every == 1
    assert args.idle_sleep_seconds == 0.25
    assert args.workers is None  # default resolves to settings.crawl_workers

    resident = parser.parse_args(["frontier-loop"])
    assert resident.max_iterations is None
    assert not hasattr(resident, "max_seconds")


def test_parser_run_topic_has_no_implicit_package_generation() -> None:
    parser = build_parser()

    args = parser.parse_args(["run-topic", "--no-seed", "--max-iterations", "3"])

    assert args.command == "run-topic"
    assert args.no_seed is True
    assert args.max_iterations == 3
    assert not hasattr(args, "no_extractor")
    assert not hasattr(args, "extractor_top_apex")
    assert not hasattr(args, "extractor_min_captures")


def test_parser_includes_plan_run_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["plan-run", "--max-plans", "3"])
    assert args.command == "plan-run"
    assert args.max_plans == 3
    assert args.plan_id is None
    assert not hasattr(args, "timeout_seconds")
    assert not hasattr(args, "no_progress_timeout_seconds")

    args = parser.parse_args(["plan-run", "--plan-id", "42"])
    assert args.plan_id == 42
    assert not hasattr(args, "force")












def test_main_print_config_redacts_sensitive_values(capsys) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://main:db-secret@localhost/db",
        site_ai_data_database_url=(
            "postgresql+psycopg://site_ai_data:data-secret@localhost/db"
        ),
        site_ai_backend_control_database_url=(
            "postgresql+psycopg://site_ai_control:control-secret@localhost/db"
        ),
        secret_key="super-secret-key",
        credential_encryption_key="credential-encryption-secret",
        twocaptcha_api_key="two-captcha-secret",
        capsolver_api_key="capsolver-secret",
    )

    with patch.object(sys, "argv", ["webarchiver", "print-config"]), patch(
        "webarchiver.main.get_settings",
        return_value=settings,
    ):
        main()

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["database_url"] == "[REDACTED]"
    assert payload["site_ai_data_database_url"] == "[REDACTED]"
    assert payload["site_ai_backend_control_database_url"] == "[REDACTED]"
    assert payload["secret_key"] == "[REDACTED]"
    assert payload["credential_encryption_key"] == "[REDACTED]"
    assert payload["twocaptcha_api_key"] == "[REDACTED]"
    assert payload["capsolver_api_key"] == "[REDACTED]"
    assert payload["host"] == "0.0.0.0"
    assert "db-secret" not in output
    assert "data-secret" not in output
    assert "control-secret" not in output
    assert "super-secret-key" not in output
    assert "credential-encryption-secret" not in output
    assert "two-captcha-secret" not in output
    assert "capsolver-secret" not in output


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
        "webarchiver.cli.operator_commands.build_ai_provider_status",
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
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch("webarchiver.cli.operator_commands.build_readiness_snapshot", return_value=payload) as build_snapshot:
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
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.cli.operator_commands.build_readiness_snapshot",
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


def test_main_validate_config_prints_payload(capsys) -> None:
    payload = {"status": "valid", "errors": []}

    with patch.object(sys, "argv", ["webarchiver", "validate-config"]), patch(
        "webarchiver.cli.operator_commands.validate_config",
        return_value=payload,
    ) as validate:
        main()

    validate.assert_called_once()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_validate_config_exits_nonzero_on_invalid_config(capsys) -> None:
    payload = {"status": "invalid", "errors": [{"message": "bad"}]}

    with patch.object(sys, "argv", ["webarchiver", "validate-config"]), patch(
        "webarchiver.cli.operator_commands.validate_config",
        return_value=payload,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    assert json.loads(capsys.readouterr().out) == payload


def test_main_route_inventory_prints_routes(capsys) -> None:
    routes = [{"path": "/api/readiness", "methods": ["GET"]}]

    with patch.object(sys, "argv", ["webarchiver", "route-inventory"]), patch(
        "webarchiver.cli.operator_commands.build_route_inventory",
        return_value=routes,
    ) as inventory:
        main()

    inventory.assert_called_once()
    assert json.loads(capsys.readouterr().out) == {"routes": routes}


def test_main_route_inventory_writes_markdown(capsys) -> None:
    payload = {"status": "written", "path": "docs/api-route-inventory.md", "route_count": 3}

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "route-inventory", "--output", "docs/api-route-inventory.md"],
    ), patch("webarchiver.cli.operator_commands.write_route_inventory_markdown", return_value=payload) as writer:
        main()

    writer.assert_called_once()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_schema_drift_check_prints_status_and_closes_session(capsys) -> None:
    db = MagicMock()
    db.connection.return_value = object()
    session_factory = MagicMock(return_value=db)
    payload = {"status": "ready", "expected_revision": "0001_fresh_schema"}

    with patch.object(sys, "argv", ["webarchiver", "schema-drift-check"]), patch(
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch("webarchiver.cli.operator_commands.build_schema_status", return_value=payload) as build_status:
        main()

    session_factory.assert_called_once_with()
    build_status.assert_called_once_with(db.connection.return_value)
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_database_status_prints_sanitized_identity_and_closes_session(
    capsys,
) -> None:
    db = MagicMock()
    db.execute.return_value.mappings.return_value.one.return_value = {
        "database_name": "webarchiver",
        "session_role": "webarchiver_app",
        "current_role": "webarchiver_owner",
        "schema_name": "public",
        "postgresql_version": "18.6",
        "postgresql_version_num": 180006,
    }
    session_factory = MagicMock(return_value=db)

    with patch.object(sys, "argv", ["webarchiver", "database-status"]), patch(
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ):
        main()

    session_factory.assert_called_once_with()
    db.execute.assert_called_once()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == {
        "status": "ready",
        "database": "webarchiver",
        "session_role": "webarchiver_app",
        "current_role": "webarchiver_owner",
        "schema": "public",
        "postgresql_version": "18.6",
        "postgresql_version_num": 180006,
    }


def test_main_reset_local_schema_requires_confirmation(capsys) -> None:
    with patch.object(sys, "argv", ["webarchiver", "reset-local-schema"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("expected SystemExit")

    payload = json.loads(capsys.readouterr().out)
    assert payload["error_kind"] == "ConfirmationRequired"


def test_main_reset_local_schema_runs_reset_and_optional_bootstrap(capsys) -> None:
    reset_db = MagicMock()
    reset_connection = object()
    reset_db.get_bind.return_value.connect.return_value.__enter__.return_value = (
        reset_connection
    )
    bootstrap_db = MagicMock()
    session_factory = MagicMock(side_effect=[reset_db, bootstrap_db])
    schema_payload = {"status": "ready"}
    database_runtime = MagicMock()
    database_runtime.__enter__.return_value = database_runtime
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )
    archive_service = MagicMock()
    archive_service.bootstrap.return_value = {"default_package_id": 0}

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "reset-local-schema", "--i-understand-data-loss", "--bootstrap"],
    ), patch("webarchiver.cli.operator_commands.SessionLocal", session_factory), patch(
        "webarchiver.cli.operator_commands.reset_schema",
        return_value=schema_payload,
    ) as reset, patch(
        "webarchiver.main.build_project_database_runtime",
        return_value=database_runtime,
    ), patch(
        "webarchiver.application.archive_service.ArchiveService",
        return_value=archive_service,
    ), patch(
        "webarchiver.cli.operator_commands.current_execution_scope",
        return_value=execution_scope,
    ), patch("webarchiver.api.runtime.SiteAiRuntimeManager") as runtime_manager:
        main()

    runtime_manager.assert_not_called()
    database_runtime.maintenance_scope.assert_called_once_with(
        recover_on_success=True
    )
    reset.assert_called_once_with(
        reset_connection,
        execution_scope=execution_scope,
    )
    archive_service.bootstrap.assert_called_once_with(bootstrap_db)
    reset_db.close.assert_called_once_with()
    bootstrap_db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == {
        "schema": schema_payload,
        "bootstrap": {"default_package_id": 0},
    }


def test_main_reset_without_bootstrap_leaves_execution_latch_closed(capsys) -> None:
    reset_db = MagicMock()
    reset_connection = object()
    reset_db.get_bind.return_value.connect.return_value.__enter__.return_value = (
        reset_connection
    )
    session_factory = MagicMock(return_value=reset_db)
    database_runtime = MagicMock()
    database_runtime.__enter__.return_value = database_runtime
    execution_scope = SimpleNamespace(
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )
    archive_service = MagicMock()

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "reset-local-schema", "--i-understand-data-loss"],
    ), patch(
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.cli.operator_commands.reset_schema",
        return_value={"status": "ready"},
    ), patch(
        "webarchiver.main.build_project_database_runtime",
        return_value=database_runtime,
    ), patch(
        "webarchiver.application.archive_service.ArchiveService",
        return_value=archive_service,
    ), patch(
        "webarchiver.cli.operator_commands.current_execution_scope",
        return_value=execution_scope,
    ):
        main()

    database_runtime.maintenance_scope.assert_called_once_with(
        recover_on_success=False
    )
    archive_service.bootstrap.assert_not_called()
    assert json.loads(capsys.readouterr().out) == {
        "schema": {"status": "ready"}
    }


def test_main_ai_provider_smoke_prints_sanitized_smoke_result(capsys) -> None:
    smoke_result = {
        "status": "ok",
        "stage": "version",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": True,
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-smoke"]), patch(
        "webarchiver.cli.operator_commands.build_ai_provider_smoke",
        return_value=smoke_result,
    ) as build_smoke:
        main()

    build_smoke.assert_called_once_with(mode="version")
    output = capsys.readouterr().out
    assert '"stage": "version"' in output
    assert "api_key" not in output


def test_main_ai_provider_smoke_exits_nonzero_on_error(capsys) -> None:
    smoke_result = {
        "status": "error",
        "stage": "version",
        "error_kind": "LLMProviderError",
        "message": "model request failed: PermissionDeniedError status_code=403 code=insufficient_quota",
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-smoke"]), patch(
        "webarchiver.cli.operator_commands.build_ai_provider_smoke",
        return_value=smoke_result,
    ) as build_smoke:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    build_smoke.assert_called_once_with(mode="version")
    output = capsys.readouterr().out
    assert '"status": "error"' in output
    assert "insufficient_quota" in output


def test_main_productization_gate_prints_gate_and_exits_zero_when_ready(capsys) -> None:
    gate = {
        "status": "ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_version_smoke": True,
            "schema_ready": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["Productization gate checks are ready"],
    }

    with patch.object(sys, "argv", ["webarchiver", "productization-gate"]), patch(
        "webarchiver.cli.operator_commands.build_productization_gate",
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
        "webarchiver.cli.operator_commands.ai_response_cache_maintenance_profile",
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


def test_main_ai_response_cache_clear_requires_confirmation(capsys) -> None:
    with patch.object(sys, "argv", ["webarchiver", "ai-response-cache-clear"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("expected SystemExit")

    payload = json.loads(capsys.readouterr().out)
    assert payload["error_kind"] == "ConfirmationRequired"


def test_main_ai_response_cache_clear_prints_profile(capsys) -> None:
    expected = {
        "profile": "webarchiver-ai-provider-local-json-response-cache-clear-v1",
        "deleted_entry_count": 2,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "ai-response-cache-clear",
            "--cache-dir",
            "/tmp/cache",
            "--i-understand-cache-loss",
        ],
    ), patch(
        "webarchiver.cli.operator_commands.ai_response_cache_clear_profile",
        return_value=expected,
    ) as clear:
        main()

    clear.assert_called_once_with(cache_dir="/tmp/cache")
    assert json.loads(capsys.readouterr().out) == expected


def test_main_productization_gate_exits_nonzero_when_gate_not_ready(capsys) -> None:
    gate = {
        "status": "not_ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_version_smoke": False,
            "schema_ready": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["AI provider version smoke failed"],
    }

    with patch.object(sys, "argv", ["webarchiver", "productization-gate"]), patch(
        "webarchiver.cli.operator_commands.build_productization_gate",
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
    from webarchiver.cli.gate import generate_secret_key

    secret = generate_secret_key()

    assert len(secret) >= 32
    assert "\n" not in secret
    assert " " not in secret
    assert secret not in {"change-me-in-production", "replace-with-at-least-32-random-characters"}


def test_generate_multipart_boundary_returns_high_entropy_token() -> None:
    from webarchiver.request_identity import (
        generate_multipart_boundary,
        validate_multipart_boundary,
    )

    first = generate_multipart_boundary()
    second = generate_multipart_boundary()

    assert first != second
    assert len(first) == 64
    assert validate_multipart_boundary(first, fixed=True) == first


def test_build_productization_gate_requires_configured_provider_and_version_smoke() -> None:
    from webarchiver.cli.gate import build_productization_gate

    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    smoke = {
        "status": "ok",
        "stage": "version",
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
    schema = {"status": "ready"}

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        schema_status_fn=MagicMock(return_value=schema),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate == {
        "status": "ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_version_smoke": True,
            "schema_ready": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["Productization gate checks are ready"],
        "ai_provider": provider_status,
        "ai_provider_smoke": smoke,
        "schema": schema,
        "readiness": readiness,
    }


def test_build_productization_gate_reports_version_smoke_failure_without_leaking_secrets() -> None:
    from webarchiver.cli.gate import build_productization_gate

    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    smoke = {
        "status": "error",
        "stage": "version",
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
    schema = {"status": "ready"}

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        schema_status_fn=MagicMock(return_value=schema),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_version_smoke": False,
        "schema_ready": True,
        "readiness_snapshot_ready": True,
    }
    assert gate["reasons"] == ["AI provider version smoke failed"]
    assert "must-not-leak" not in str(gate)
    assert "api_key_configured" in str(gate)


def test_build_productization_gate_requires_ready_readiness_snapshot() -> None:
    from webarchiver.cli.gate import build_productization_gate

    provider_status = {"status": "configured", "api_key_configured": True}
    smoke = {"status": "ok", "stage": "version", "summary_present": True}
    readiness = {
        "readiness_summary": {
            "status": "not_ready",
            "checks": {"production_secret_configured": False},
            "reasons": ["production secret key is not configured"],
        }
    }
    schema = {"status": "ready"}

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        schema_status_fn=MagicMock(return_value=schema),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_version_smoke": True,
        "schema_ready": True,
        "readiness_snapshot_ready": False,
    }
    assert gate["reasons"] == ["Readiness snapshot is not ready"]
    assert gate["readiness"] == readiness


def test_build_productization_gate_reports_schema_drift_before_readiness_details() -> None:
    from webarchiver.cli.gate import build_productization_gate

    schema = {
        "status": "not_ready",
        "expected_revision": "0001_fresh_schema",
        "current_revision": None,
        "missing_columns": {"apex_domains": ["current_site_ai_package_id"]},
    }
    readiness = {
        "readiness_summary": {
            "status": "not_ready",
            "checks": {"db_schema_ready": False},
            "reasons": ["database schema is not current"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value={"status": "configured", "api_key_configured": True}),
        smoke_fn=MagicMock(return_value={"status": "ok", "stage": "version", "summary_present": True}),
        schema_status_fn=MagicMock(return_value=schema),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"]["schema_ready"] is False
    assert "Database schema is not current" in gate["reasons"]
    assert gate["schema"] == schema


def test_build_productization_gate_returns_structured_readiness_error() -> None:
    from webarchiver.cli.gate import build_productization_gate

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value={"status": "configured", "api_key_configured": True}),
        smoke_fn=MagicMock(return_value={"status": "ok", "stage": "version", "summary_present": True}),
        schema_status_fn=MagicMock(return_value={"status": "ready"}),
        readiness_snapshot_fn=MagicMock(side_effect=RuntimeError("database unavailable for sk-" + ("a" * 24))),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_version_smoke": True,
        "schema_ready": True,
        "readiness_snapshot_ready": False,
    }
    assert gate["reasons"] == ["Readiness snapshot failed"]
    assert gate["readiness"] == {
        "status": "error",
        "error_kind": "RuntimeError",
        "message": "database unavailable for [REDACTED]",
    }


def test_build_ai_provider_smoke_reports_cli_version(monkeypatch) -> None:
    from webarchiver.cli.gate import build_ai_provider_smoke

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr("webarchiver.cli.gate.shutil.which", lambda binary: "/usr/bin/codex")
    result = build_ai_provider_smoke(
        runner=lambda: SimpleNamespace(returncode=0, stdout="codex 0.137.0\n", stderr="")
    )
    assert result["status"] == "ok"
    assert result["summary_present"] is True
    assert result["transport"] == "cli"
    assert result["version"] == "codex 0.137.0"
    assert result["provider_status"]["binary"] == "codex"


def test_build_ai_provider_smoke_reports_missing_binary(monkeypatch) -> None:
    from webarchiver.cli.gate import build_ai_provider_smoke

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr("webarchiver.cli.gate.shutil.which", lambda binary: None)
    result = build_ai_provider_smoke()
    assert result["status"] == "error"
    assert result["stage"] == "which"
    assert result["summary_present"] is False
    assert result["provider_status"]["binary"] == "claude"


def test_build_ai_provider_smoke_reports_small_prompt_as_unsupported() -> None:
    from webarchiver.cli.gate import build_ai_provider_smoke

    result = build_ai_provider_smoke(mode="small-prompt")

    assert result["status"] == "error"
    assert result["stage"] == "small_prompt"
    assert result["error_kind"] == "UnsupportedProbe"
    assert result["summary_present"] is False


def test_build_ai_provider_smoke_can_run_site_ai_agent_preflight() -> None:
    from webarchiver.cli.gate import build_ai_provider_smoke

    with patch(
        "webarchiver.cli.gate.build_site_ai_agent_preflight",
        return_value={"status": "ready"},
    ):
        result = build_ai_provider_smoke(mode="site-ai-agent-preflight")

    assert result["status"] == "ok"
    assert result["stage"] == "site_ai_agent_preflight"
    assert result["summary_present"] is True


def test_build_ai_provider_smoke_redacts_secret_shaped_failure_messages(monkeypatch) -> None:
    from webarchiver.cli.gate import build_ai_provider_smoke

    monkeypatch.setattr("webarchiver.cli.gate.shutil.which", lambda binary: "/usr/bin/codex")
    leaked_key = "sk-" + "a" * 40

    def boom():
        raise RuntimeError(f"boom {leaked_key}")

    result = build_ai_provider_smoke(runner=boom)
    assert result["status"] == "error"
    assert result["summary_present"] is False
    assert leaked_key not in str(result)


def test_main_bootstrap_runs_archive_service_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.bootstrap.return_value = {"default_package_id": 0}
    scope = SimpleNamespace(
        can_execute=True,
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )
    database_runtime = MagicMock()
    database_runtime.__enter__.return_value = database_runtime
    database_runtime.maintenance_scope.return_value.__enter__.return_value = scope

    with patch.object(sys, "argv", ["webarchiver", "bootstrap"]), patch(
        "webarchiver.db.session.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.build_project_database_runtime",
        return_value=database_runtime,
    ), patch(
        "webarchiver.application.archive_service.ArchiveService",
        return_value=archive_service,
    ), patch("webarchiver.api.runtime.SiteAiRuntimeManager") as runtime_manager:
        main()

    runtime_manager.assert_not_called()
    database_runtime.maintenance_scope.assert_called_once_with()
    session_factory.assert_called_once_with()
    archive_service.bootstrap.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert '"default_package_id": 0' in capsys.readouterr().out


def test_main_storage_audit_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"mode": "audit", "orphan_count": 1, "orphan_keys": ["tmp/orphan.bin"]}

    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--prefix", "tmp/", "--limit", "5"]), patch(
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch("webarchiver.cli.operator_commands.audit_artifact_storage", return_value=report) as audit_storage:
        main()

    session_factory.assert_called_once_with()
    audit_storage.assert_called_once_with(db, prefix="tmp/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"mode": "audit"' in output
    assert '"orphan_count": 1' in output


def test_main_storage_health_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "webarchiver-artifact-storage-health-v1", "status": "healthy"}

    with patch.object(sys, "argv", ["webarchiver", "storage-health", "--prefix", "get-artifacts/"]), patch(
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch("webarchiver.cli.operator_commands.build_artifact_storage_health", return_value=report) as health:
        main()

    session_factory.assert_called_once_with()
    health.assert_called_once_with(db, prefix="get-artifacts/")
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_site_ai_agent_preflight_prints_report(capsys) -> None:
    report = {"profile": "webarchiver-site-ai-agent-preflight-v1", "status": "ready"}
    settings = SimpleNamespace(
        site_ai_data_database_url="postgresql+psycopg://site_ai@localhost/data"
    )

    with patch.object(sys, "argv", ["webarchiver", "site-ai-agent-preflight"]), patch(
        "webarchiver.cli.operator_commands.build_site_ai_agent_preflight",
        return_value=report,
    ) as preflight, patch(
        "webarchiver.cli.operator_commands.get_settings",
        return_value=settings,
    ):
        main()

    preflight.assert_called_once_with(settings.site_ai_data_database_url)
    assert json.loads(capsys.readouterr().out) == report


def test_main_site_ai_agent_preflight_exits_nonzero_when_not_ready(capsys) -> None:
    report = {"profile": "webarchiver-site-ai-agent-preflight-v1", "status": "not_ready"}
    settings = SimpleNamespace(
        site_ai_data_database_url="postgresql+psycopg://site_ai@localhost/data"
    )

    with patch.object(sys, "argv", ["webarchiver", "site-ai-agent-preflight"]), patch(
        "webarchiver.cli.operator_commands.build_site_ai_agent_preflight",
        return_value=report,
    ) as preflight, patch(
        "webarchiver.cli.operator_commands.get_settings",
        return_value=settings,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    preflight.assert_called_once_with(settings.site_ai_data_database_url)
    assert json.loads(capsys.readouterr().out) == report































































































































































































































































































def test_main_frontier_loop_runs_single_threaded_iteration_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.run_next_frontier.return_value = {"status": "captured"}
    scope = SimpleNamespace(
        can_execute=True,
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )
    execution = MagicMock()
    execution.execution_scope.return_value.__enter__.return_value = scope
    runtime = SimpleNamespace(
        execution=execution,
        archive_service=archive_service,
        plan_runner=MagicMock(),
        frontier_runner=archive_service.frontier_runner,
    )
    manager = MagicMock()
    manager.start = AsyncMock()
    manager.stop = AsyncMock()
    manager.require_runtime.return_value = runtime

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-loop",
            "--workers",
            "0",
            "--max-iterations",
            "1",
            "--progress-every",
            "99",
        ],
    ), patch("webarchiver.db.session.SessionLocal", session_factory), patch(
        "webarchiver.api.runtime.SiteAiRuntimeManager",
        return_value=manager,
    ), patch("webarchiver.ai.online_model.save_model"):
        main()

    manager.start.assert_awaited_once_with()
    manager.stop.assert_awaited_once_with()
    # one session per iteration plus one for the final outcome flush
    assert session_factory.call_count == 2
    archive_service.run_next_frontier.assert_called_once_with(
        db,
        global_scope=scope,
    )
    archive_service.frontier_runner.flush.assert_called_once_with(
        db,
        global_scope=scope,
    )
    assert db.close.call_count == 2
    assert json.loads(capsys.readouterr().out) == {
        "elapsed_seconds": 0.0,
        "iterations": 1,
        "status_counts": {"captured": 1},
        "stop_reason": "max_iterations",
    }


def test_run_topic_only_orchestrates_seed_and_frontier(capsys) -> None:
    from webarchiver.cli.workflow_commands import run_topic

    args = SimpleNamespace(
        max_iterations=3,
        max_seconds=30.0,
        no_seed=True,
        reset=False,
    )
    topic = SimpleNamespace(canonical_name="example", seed_urls=[])
    totals_db = MagicMock()
    totals_db.execute.return_value.one.return_value = (7, 5, 2)
    session_factory = MagicMock(return_value=totals_db)
    frontier_summary = {
        "stop_reason": "queue_exhausted",
        "iterations": 3,
        "elapsed_seconds": 1.0,
        "status_counts": {"captured": 3},
    }

    with patch(
        "webarchiver.cli.workflow_commands._frontier_loop",
        return_value=frontier_summary,
    ) as frontier_loop, patch(
        "webarchiver.cli.workflow_commands._flush_frontier",
    ) as flush_frontier, patch(
        "webarchiver.scoring.topic_profile.load_topic_profile",
        return_value=topic,
    ), patch("webarchiver.ai.online_model.save_model") as save_model:
        archive_service = MagicMock()
        scope = SimpleNamespace(
            can_execute=True,
            assert_active=MagicMock(),
            quarantine=MagicMock(),
        )
        execution = MagicMock()
        execution.execution_scope.return_value.__enter__.return_value = scope
        runtime = SimpleNamespace(
            execution=execution,
            archive_service=archive_service,
            plan_runner=object(),
        )
        run_topic(
            args,
            runtime=runtime,
            session_factory=session_factory,
        )

    frontier_loop.assert_called_once_with(
        runtime,
        session_factory=session_factory,
        max_seconds=30.0,
        max_iterations=3,
        idle_sleep_seconds=1.0,
        progress_every=10,
        label="run-topic loop iter",
    )
    flush_frontier.assert_called_once_with(
        runtime,
        session_factory=session_factory,
    )
    save_model.assert_called_once_with()
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"] == {"frontier_loop": frontier_summary}
    assert payload["totals"] == {
        "urls": 7,
        "fetched_urls": 5,
        "get_captures": 2,
    }


def test_run_background_maintenance_daemon_force_enables_service_and_stops() -> None:
    service = MagicMock()
    service.config = SimpleNamespace(enabled=False)
    service.status_snapshot.side_effect = [
        {"enabled": True, "runtime_frontier_queue": {"status": "active"}},
        {"enabled": True, "runtime_frontier_queue": {"status": "active", "tick_count": 1}},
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
    assert result["initial_background_maintenance"]["runtime_frontier_queue"]["status"] == "active"
    assert result["final_background_maintenance"]["runtime_frontier_queue"]["tick_count"] == 1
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

    frontier_runner = object()
    runtime = SimpleNamespace(frontier_runner=frontier_runner)
    manager = MagicMock()
    manager.start = AsyncMock()
    manager.stop = AsyncMock()
    manager.require_runtime.return_value = runtime

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "background-maintenance-daemon", "--max-run-seconds", "0"],
    ), patch(
        "webarchiver.api.runtime.SiteAiRuntimeManager",
        return_value=manager,
    ), patch("webarchiver.main.run_background_maintenance") as run_background:
        run_background.side_effect = lambda *_args, **_kwargs: print(json.dumps(payload))
        main()

    manager.start.assert_awaited_once_with()
    manager.stop.assert_awaited_once_with()
    run_background.assert_called_once_with(
        ANY,
        ANY,
        frontier_runner=frontier_runner,
    )
    assert json.loads(capsys.readouterr().out) == payload
