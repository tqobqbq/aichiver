from __future__ import annotations

import json

import sys

from types import SimpleNamespace

from unittest.mock import ANY, MagicMock, patch

from aichiver.main import main

from aichiver.settings import Settings


def test_main_print_config_redacts_sensitive_values(capsys) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://main:db-secret@localhost/db",
        secret_key="super-secret-key",
        credential_encryption_key="credential-encryption-secret",
        twocaptcha_api_key="two-captcha-secret",
        capsolver_api_key="capsolver-secret",
    )

    with (
        patch.object(sys, "argv", ["aichiver", "print-config"]),
        patch(
            "aichiver.main.get_settings",
            return_value=settings,
        ),
    ):
        main()

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["database_url"] == "[REDACTED]"
    assert payload["secret_key"] == "[REDACTED]"
    assert payload["credential_encryption_key"] == "[REDACTED]"
    assert payload["twocaptcha_api_key"] == "[REDACTED]"
    assert payload["capsolver_api_key"] == "[REDACTED]"
    assert payload["host"] == "0.0.0.0"
    assert "db-secret" not in output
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

    with (
        patch.object(sys, "argv", ["aichiver", "ai-provider-status"]),
        patch(
            "aichiver.cli.operator_commands.build_authoring_provider_status",
            return_value=provider_status,
        ) as build_status,
    ):
        main()

    build_status.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"status": "configured"' in output
    assert '"api_key_configured": true' in output
    assert '"api_key_source": "codex_auth_json"' in output
    sanitized_field_names = output.replace("api_key_configured", "").replace(
        "api_key_source", ""
    )
    assert "api_key" not in sanitized_field_names


def test_main_readiness_snapshot_prints_payload_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    payload = {
        "execution_readiness": {
            "status": "not_ready",
            "reasons": ["production secret key is not configured"],
            "checks": {"production_secret_configured": False},
        },
    }

    with (
        patch.object(sys, "argv", ["aichiver", "readiness-snapshot"]),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.cli.operator_commands.build_readiness_snapshot",
            return_value=payload,
        ) as build_snapshot,
    ):
        main()

    session_factory.assert_called_once_with()
    build_snapshot.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_readiness_snapshot_prints_structured_error_and_closes_session(
    capsys,
) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    leaked_key = "sk-" + ("a" * 24)

    with (
        patch.object(sys, "argv", ["aichiver", "readiness-snapshot"]),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.cli.operator_commands.build_readiness_snapshot",
            side_effect=RuntimeError(f"database unavailable for {leaked_key}"),
        ) as build_snapshot,
    ):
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

    with (
        patch.object(sys, "argv", ["aichiver", "validate-config"]),
        patch(
            "aichiver.cli.operator_commands.validate_config",
            return_value=payload,
        ) as validate,
    ):
        main()

    validate.assert_called_once()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_validate_config_exits_nonzero_on_invalid_config(capsys) -> None:
    payload = {"status": "invalid", "errors": [{"message": "bad"}]}

    with (
        patch.object(sys, "argv", ["aichiver", "validate-config"]),
        patch(
            "aichiver.cli.operator_commands.validate_config",
            return_value=payload,
        ),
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

    with (
        patch.object(sys, "argv", ["aichiver", "route-inventory"]),
        patch(
            "aichiver.cli.operator_commands.build_route_inventory",
            return_value=routes,
        ) as inventory,
    ):
        main()

    inventory.assert_called_once()
    assert json.loads(capsys.readouterr().out) == {"routes": routes}


def test_main_route_inventory_writes_markdown(capsys) -> None:
    payload = {
        "status": "written",
        "path": "docs/api-route-inventory.md",
        "route_count": 3,
    }

    with (
        patch.object(
            sys,
            "argv",
            [
                "aichiver",
                "route-inventory",
                "--output",
                "docs/api-route-inventory.md",
            ],
        ),
        patch(
            "aichiver.cli.operator_commands.write_route_inventory_markdown",
            return_value=payload,
        ) as writer,
    ):
        main()

    writer.assert_called_once()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_schema_drift_check_prints_status_and_closes_session(capsys) -> None:
    db = MagicMock()
    db.connection.return_value = object()
    session_factory = MagicMock(return_value=db)
    payload = {"status": "ready", "expected_revision": "0001_fresh_schema"}

    with (
        patch.object(sys, "argv", ["aichiver", "schema-drift-check"]),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.cli.operator_commands.build_schema_status",
            return_value=payload,
        ) as build_status,
    ):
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
        "database_name": "aichiver",
        "session_role": "aichiver_app",
        "current_role": "aichiver_owner",
        "schema_name": "public",
        "postgresql_version": "18.6",
        "postgresql_version_num": 180006,
    }
    session_factory = MagicMock(return_value=db)

    with (
        patch.object(sys, "argv", ["aichiver", "database-status"]),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
    ):
        main()

    session_factory.assert_called_once_with()
    db.execute.assert_called_once()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == {
        "status": "ready",
        "database": "aichiver",
        "session_role": "aichiver_app",
        "current_role": "aichiver_owner",
        "schema": "public",
        "postgresql_version": "18.6",
        "postgresql_version_num": 180006,
    }


def test_main_reset_local_schema_requires_confirmation(capsys) -> None:
    with patch.object(sys, "argv", ["aichiver", "reset-local-schema"]):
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
    bootstrap_service = MagicMock()
    bootstrap_service.bootstrap.return_value = {"default_package_id": 0}

    with (
        patch.object(
            sys,
            "argv",
            [
                "aichiver",
                "reset-local-schema",
                "--i-understand-data-loss",
                "--bootstrap",
            ],
        ),
        patch("aichiver.cli.operator_commands.SessionLocal", session_factory),
        patch(
            "aichiver.cli.operator_commands.reset_schema",
            return_value=schema_payload,
        ) as reset,
        patch(
            "aichiver.main.build_project_database_runtime",
            return_value=database_runtime,
        ),
        patch(
            "aichiver.application.platform.bootstrap.DatabaseBootstrapService",
            return_value=bootstrap_service,
        ),
        patch(
            "aichiver.cli.operator_commands.current_execution_scope",
            return_value=execution_scope,
        ),
        patch(
            "aichiver.composition.execution_bootstrap.build_execution_runtime"
        ) as runtime_builder,
    ):
        main()

    runtime_builder.assert_not_called()
    database_runtime.maintenance_scope.assert_called_once_with(recover_on_success=True)
    reset.assert_called_once_with(
        reset_connection,
        execution_scope=execution_scope,
    )
    bootstrap_service.bootstrap.assert_called_once_with(bootstrap_db)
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
    bootstrap_service = MagicMock()

    with (
        patch.object(
            sys,
            "argv",
            ["aichiver", "reset-local-schema", "--i-understand-data-loss"],
        ),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.cli.operator_commands.reset_schema",
            return_value={"status": "ready"},
        ),
        patch(
            "aichiver.main.build_project_database_runtime",
            return_value=database_runtime,
        ),
        patch(
            "aichiver.application.platform.bootstrap.DatabaseBootstrapService",
            return_value=bootstrap_service,
        ),
        patch(
            "aichiver.cli.operator_commands.current_execution_scope",
            return_value=execution_scope,
        ),
    ):
        main()

    database_runtime.maintenance_scope.assert_called_once_with(recover_on_success=False)
    bootstrap_service.bootstrap.assert_not_called()
    assert json.loads(capsys.readouterr().out) == {"schema": {"status": "ready"}}


def test_main_ai_provider_smoke_prints_sanitized_smoke_result(capsys) -> None:
    smoke_result = {
        "status": "ok",
        "stage": "version",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": True,
    }

    with (
        patch.object(sys, "argv", ["aichiver", "ai-provider-smoke"]),
        patch(
            "aichiver.cli.operator_commands.build_ai_provider_smoke",
            return_value=smoke_result,
        ) as build_smoke,
    ):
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

    with (
        patch.object(sys, "argv", ["aichiver", "ai-provider-smoke"]),
        patch(
            "aichiver.cli.operator_commands.build_ai_provider_smoke",
            return_value=smoke_result,
        ) as build_smoke,
    ):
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
        "profile": "aichiver-productization-gate-v2",
        "status": "ready",
        "degraded": True,
        "reasons": ["Accepted-package execution gate is ready"],
    }

    with (
        patch.object(sys, "argv", ["aichiver", "productization-gate"]),
        patch(
            "aichiver.cli.operator_commands.build_productization_gate",
            return_value=gate,
        ) as build_gate,
    ):
        main()

    build_gate.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == gate


def test_main_ai_response_cache_maintenance_prints_profile(capsys) -> None:
    expected = {
        "profile": "aichiver-ai-provider-local-json-response-cache-maintenance-v1",
        "deleted_entry_count": 2,
    }

    with (
        patch.object(
            sys,
            "argv",
            [
                "aichiver",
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
        ),
        patch(
            "aichiver.cli.operator_commands.ai_response_cache_maintenance_profile",
            return_value=expected,
        ) as maintenance,
    ):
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
    with patch.object(sys, "argv", ["aichiver", "ai-response-cache-clear"]):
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
        "profile": "aichiver-ai-provider-local-json-response-cache-clear-v1",
        "deleted_entry_count": 2,
    }

    with (
        patch.object(
            sys,
            "argv",
            [
                "aichiver",
                "ai-response-cache-clear",
                "--cache-dir",
                "/tmp/cache",
                "--i-understand-cache-loss",
            ],
        ),
        patch(
            "aichiver.cli.operator_commands.ai_response_cache_clear_profile",
            return_value=expected,
        ) as clear,
    ):
        main()

    clear.assert_called_once_with(cache_dir="/tmp/cache")
    assert json.loads(capsys.readouterr().out) == expected


def test_main_productization_gate_exits_nonzero_when_gate_not_ready(capsys) -> None:
    gate = {
        "profile": "aichiver-productization-gate-v2",
        "status": "not_ready",
        "degraded": False,
        "reasons": ["Database schema is not current"],
    }

    with (
        patch.object(sys, "argv", ["aichiver", "productization-gate"]),
        patch(
            "aichiver.cli.operator_commands.build_productization_gate",
            return_value=gate,
        ) as build_gate,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    build_gate.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == gate


def test_main_bootstrap_runs_database_bootstrap_service_and_closes_session(
    capsys,
) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    bootstrap_service = MagicMock()
    bootstrap_service.bootstrap.return_value = {"default_package_id": 0}
    scope = SimpleNamespace(
        can_execute=True,
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )
    database_runtime = MagicMock()
    database_runtime.__enter__.return_value = database_runtime
    database_runtime.maintenance_scope.return_value.__enter__.return_value = scope

    with (
        patch.object(sys, "argv", ["aichiver", "bootstrap"]),
        patch(
            "aichiver.db.session.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.main.build_project_database_runtime",
            return_value=database_runtime,
        ),
        patch(
            "aichiver.application.platform.bootstrap.DatabaseBootstrapService",
            return_value=bootstrap_service,
        ),
        patch(
            "aichiver.composition.execution_bootstrap.build_execution_runtime"
        ) as runtime_builder,
    ):
        main()

    runtime_builder.assert_not_called()
    database_runtime.maintenance_scope.assert_called_once_with()
    session_factory.assert_called_once_with()
    bootstrap_service.bootstrap.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert '"default_package_id": 0' in capsys.readouterr().out


def test_main_storage_audit_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"mode": "audit", "orphan_count": 1, "orphan_keys": ["tmp/orphan.bin"]}

    with (
        patch.object(
            sys,
            "argv",
            ["aichiver", "storage-audit", "--prefix", "tmp/", "--limit", "5"],
        ),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.cli.operator_commands.audit_artifact_storage",
            return_value=report,
        ) as audit_storage,
    ):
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
    report = {"profile": "aichiver-artifact-storage-health-v1", "status": "healthy"}

    with (
        patch.object(
            sys, "argv", ["aichiver", "storage-health", "--prefix", "get-artifacts/"]
        ),
        patch(
            "aichiver.cli.operator_commands.SessionLocal",
            session_factory,
        ),
        patch(
            "aichiver.cli.operator_commands.build_artifact_storage_health",
            return_value=report,
        ) as health,
    ):
        main()

    session_factory.assert_called_once_with()
    health.assert_called_once_with(db, prefix="get-artifacts/")
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_site_ai_agent_preflight_prints_report(capsys) -> None:
    report = {"profile": "aichiver-site-ai-agent-preflight-v1", "status": "ready"}
    settings = SimpleNamespace(
        database_url="postgresql+psycopg://aichiver@localhost/archive"
    )

    with (
        patch.object(sys, "argv", ["aichiver", "site-ai-agent-preflight"]),
        patch(
            "aichiver.cli.operator_commands.build_site_ai_agent_preflight",
            return_value=report,
        ) as preflight,
        patch(
            "aichiver.cli.operator_commands.get_settings",
            return_value=settings,
        ),
    ):
        main()

    preflight.assert_called_once_with(settings.database_url)
    assert json.loads(capsys.readouterr().out) == report


def test_main_site_ai_agent_preflight_exits_nonzero_when_not_ready(capsys) -> None:
    report = {
        "profile": "aichiver-site-ai-agent-preflight-v1",
        "status": "not_ready",
    }
    settings = SimpleNamespace(
        database_url="postgresql+psycopg://aichiver@localhost/archive"
    )

    with (
        patch.object(sys, "argv", ["aichiver", "site-ai-agent-preflight"]),
        patch(
            "aichiver.cli.operator_commands.build_site_ai_agent_preflight",
            return_value=report,
        ) as preflight,
        patch(
            "aichiver.cli.operator_commands.get_settings",
            return_value=settings,
        ),
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    preflight.assert_called_once_with(settings.database_url)
    assert json.loads(capsys.readouterr().out) == report


def test_main_frontier_loop_runs_single_threaded_iteration_and_closes_session(
    capsys,
) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    frontier_runner = MagicMock()
    frontier_runner.run_next.return_value = {"status": "captured"}
    scope = SimpleNamespace(
        can_execute=True,
        assert_active=MagicMock(),
        quarantine=MagicMock(),
    )
    execution = MagicMock()
    execution.execution_scope.return_value.__enter__.return_value = scope
    runtime = SimpleNamespace(
        execution_scope=execution.execution_scope,
        periodic_runner=MagicMock(),
        frontier_runner=frontier_runner,
        close=MagicMock(),
    )

    with (
        patch.object(
            sys,
            "argv",
            [
                "aichiver",
                "frontier-loop",
                "--workers",
                "0",
                "--max-iterations",
                "1",
                "--progress-every",
                "99",
            ],
        ),
        patch("aichiver.db.session.DirectSessionLocal", session_factory),
        patch(
            "aichiver.composition.coordinator.build_coordinator_runtime",
            return_value=runtime,
        ) as runtime_builder,
        patch("aichiver.learning.model.ftrl.save_model"),
    ):
        main()

    runtime_builder.assert_called_once_with()
    runtime.close.assert_called_once_with()
    # one session per iteration plus one for the final outcome flush
    assert session_factory.call_count == 2
    frontier_runner.run_next.assert_called_once_with(db)
    frontier_runner.flush.assert_called_once_with(db)
    assert db.close.call_count == 2
    assert json.loads(capsys.readouterr().out) == {
        "elapsed_seconds": 0.0,
        "iterations": 1,
        "status_counts": {"captured": 1},
        "stop_reason": "max_iterations",
    }


def test_main_background_maintenance_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "background-maintenance-daemon-run-v1",
        "status": "stopped_after_max_run_seconds",
    }

    frontier_runner = object()
    runtime = SimpleNamespace(
        frontier_runner=frontier_runner,
        close=MagicMock(),
    )

    with (
        patch.object(
            sys,
            "argv",
            ["aichiver", "background-maintenance-daemon", "--max-run-seconds", "0"],
        ),
        patch(
            "aichiver.composition.execution_bootstrap.build_execution_runtime",
            return_value=runtime,
        ) as runtime_builder,
        patch("aichiver.main.run_background_maintenance") as run_background,
    ):
        run_background.side_effect = lambda *_args, **_kwargs: print(
            json.dumps(payload)
        )
        main()

    runtime_builder.assert_called_once_with()
    runtime.close.assert_called_once_with()
    run_background.assert_called_once_with(
        ANY,
        ANY,
        frontier_runner=frontier_runner,
    )
    assert json.loads(capsys.readouterr().out) == payload
