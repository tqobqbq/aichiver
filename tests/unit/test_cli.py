from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from webarchiver.cli.background import run_background_maintenance_daemon
from webarchiver.cli.parser import build_parser
from webarchiver.main import main
from webarchiver.settings import Settings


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


def test_parser_includes_codec_hot_path_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "codec-hot-path-profile",
        "--package-dir",
        "/tmp/pkg",
        "--script-path",
        "/tmp/pkg/0.py",
        "--html-file",
        "/tmp/page.html",
        "--iterations",
        "3",
        "--warmup",
        "2",
        "--verify-round-trip",
    ])

    assert args.command == "codec-hot-path-profile"
    assert args.package_dir == "/tmp/pkg"
    assert args.script_path == "/tmp/pkg/0.py"
    assert args.html_file == "/tmp/page.html"
    assert args.iterations == 3
    assert args.warmup == 2
    assert args.verify_round_trip is True


def test_parser_includes_script_doctor_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["script-doctor", "/tmp/script.py"])

    assert args.command == "script-doctor"
    assert args.script_path == "/tmp/script.py"


def test_parser_includes_storage_audit_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--prefix", "get-artifacts/", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.delete is False
    assert args.min_age_seconds == 0


def test_parser_includes_storage_health_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-health", "--prefix", "get-artifacts/"])

    assert args.command == "storage-health"
    assert args.prefix == "get-artifacts/"


def test_parser_includes_worker_preflight_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["worker-preflight", "--check-db"])

    assert args.command == "worker-preflight"
    assert args.check_db is True


def test_parser_includes_site_ai_agent_preflight_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["site-ai-agent-preflight"])

    assert args.command == "site-ai-agent-preflight"


































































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


def test_parser_includes_plan_run_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["plan-run", "--max-plans", "3"])
    assert args.command == "plan-run"
    assert args.max_plans == 3
    assert args.plan_id is None

    args = parser.parse_args(["plan-run", "--plan-id", "42"])
    assert args.plan_id == 42
    assert args.force is False

    args = parser.parse_args(["plan-run", "--plan-id", "42", "--force"])
    assert args.plan_id == 42
    assert args.force is True


def test_plan_run_force_requires_an_explicit_plan_id() -> None:
    from webarchiver.cli.workflow_commands import run_plan_run

    try:
        run_plan_run(SimpleNamespace(plan_id=None, force=True))
    except ValueError as exc:
        assert str(exc) == "plan-run --force requires --plan-id"
    else:  # pragma: no cover - assertion clarity
        raise AssertionError("--force without --plan-id was silently ignored")












def test_main_print_config_redacts_sensitive_values(capsys) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://main:db-secret@localhost/db",
        trial_database_url="postgresql+psycopg://trial:trial-secret@localhost/db",
        secret_key="super-secret-key",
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
    assert payload["host"] == "0.0.0.0"
    assert "db-secret" not in output
    assert "trial-secret" not in output
    assert "super-secret-key" not in output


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
    db.get_bind.return_value = object()
    session_factory = MagicMock(return_value=db)
    payload = {"status": "ready", "expected_revision": "0100_drop_crawl_plans_due_index"}

    with patch.object(sys, "argv", ["webarchiver", "schema-drift-check"]), patch(
        "webarchiver.cli.operator_commands.SessionLocal",
        session_factory,
    ), patch("webarchiver.cli.operator_commands.build_schema_status", return_value=payload) as build_status:
        main()

    session_factory.assert_called_once_with()
    build_status.assert_called_once_with(db.get_bind.return_value)
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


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
    reset_db.get_bind.return_value = object()
    bootstrap_db = MagicMock()
    session_factory = MagicMock(side_effect=[reset_db, bootstrap_db])
    schema_payload = {"status": "ready"}

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "reset-local-schema", "--i-understand-data-loss", "--bootstrap"],
    ), patch("webarchiver.cli.operator_commands.SessionLocal", session_factory), patch(
        "webarchiver.cli.operator_commands.reset_schema",
        return_value=schema_payload,
    ) as reset, patch("webarchiver.main.archive_service") as archive_service:
        archive_service.bootstrap.return_value = {"seed_script_count": 4}
        main()

    reset.assert_called_once_with(reset_db.get_bind.return_value)
    archive_service.bootstrap.assert_called_once_with(bootstrap_db)
    reset_db.close.assert_called_once_with()
    bootstrap_db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == {
        "schema": schema_payload,
        "bootstrap": {"seed_script_count": 4},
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
        "expected_revision": "0100_drop_crawl_plans_due_index",
        "current_revision": "0099_add_capture_search_document_search_vector",
        "missing_columns": {"apex_domains": ["site_ai_generation_attempt_count"]},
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
    archive_service.bootstrap.return_value = {"seed_script_count": 4}

    with patch.object(sys, "argv", ["webarchiver", "bootstrap"]), patch(
        "webarchiver.cli.workflow_commands.SessionLocal",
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


def test_main_script_doctor_prints_report(capsys) -> None:
    report = {"profile": "webarchiver-script-doctor-v1", "status": "valid"}

    with patch.object(sys, "argv", ["webarchiver", "script-doctor", "/tmp/script.py"]), patch(
        "webarchiver.cli.operator_commands.build_script_doctor_report",
        return_value=report,
    ) as doctor:
        main()

    doctor.assert_called_once_with("/tmp/script.py")
    assert json.loads(capsys.readouterr().out) == report


def test_main_script_doctor_exits_nonzero_when_invalid(capsys) -> None:
    report = {"profile": "webarchiver-script-doctor-v1", "status": "invalid"}

    with patch.object(sys, "argv", ["webarchiver", "script-doctor", "/tmp/script.py"]), patch(
        "webarchiver.cli.operator_commands.build_script_doctor_report",
        return_value=report,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    assert json.loads(capsys.readouterr().out) == report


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


def test_main_worker_preflight_prints_report(capsys) -> None:
    report = {"profile": "webarchiver-worker-preflight-v1", "status": "ready"}

    with patch.object(sys, "argv", ["webarchiver", "worker-preflight", "--check-db"]), patch(
        "webarchiver.cli.operator_commands.build_worker_preflight",
        return_value=report,
    ) as preflight:
        main()

    preflight.assert_called_once()
    assert json.loads(capsys.readouterr().out) == report


def test_main_worker_preflight_exits_nonzero_when_not_ready(capsys) -> None:
    report = {"profile": "webarchiver-worker-preflight-v1", "status": "not_ready"}

    with patch.object(sys, "argv", ["webarchiver", "worker-preflight"]), patch(
        "webarchiver.cli.operator_commands.build_worker_preflight",
        return_value=report,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    assert json.loads(capsys.readouterr().out) == report


def test_main_site_ai_agent_preflight_prints_report(capsys) -> None:
    report = {"profile": "webarchiver-site-ai-agent-preflight-v1", "status": "ready"}

    with patch.object(sys, "argv", ["webarchiver", "site-ai-agent-preflight"]), patch(
        "webarchiver.cli.operator_commands.build_site_ai_agent_preflight",
        return_value=report,
    ) as preflight:
        main()

    preflight.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_site_ai_agent_preflight_exits_nonzero_when_not_ready(capsys) -> None:
    report = {"profile": "webarchiver-site-ai-agent-preflight-v1", "status": "not_ready"}

    with patch.object(sys, "argv", ["webarchiver", "site-ai-agent-preflight"]), patch(
        "webarchiver.cli.operator_commands.build_site_ai_agent_preflight",
        return_value=report,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    assert json.loads(capsys.readouterr().out) == report































































































































































































































































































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
    ), patch("webarchiver.cli.operator_commands.SessionLocal", session_factory), patch(
        "webarchiver.cli.operator_commands.repair_missing_artifact_storage_references",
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






















def test_main_frontier_loop_runs_single_threaded_iteration_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.run_next_frontier.return_value = {"status": "captured"}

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
    ), patch("webarchiver.cli.workflow_commands.SessionLocal", session_factory), patch("webarchiver.main.archive_service", archive_service):
        main()

    # one session per iteration plus one for the final outcome flush
    assert session_factory.call_count == 2
    archive_service.run_next_frontier.assert_called_once_with(db)
    archive_service.frontier_runner.flush.assert_called_once_with(db)
    assert db.close.call_count == 2
    assert json.loads(capsys.readouterr().out) == {
        "elapsed_seconds": 0.0,
        "iterations": 1,
        "status_counts": {"captured": 1},
        "stop_reason": "max_iterations",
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

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "background-maintenance-daemon", "--max-run-seconds", "0"],
    ), patch("webarchiver.cli.operator_commands.run_background_maintenance_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(max_run_seconds=0.0, force_enabled=True)
    assert json.loads(capsys.readouterr().out) == payload












