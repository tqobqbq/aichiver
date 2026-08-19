from __future__ import annotations

from aichiver.cli.parser import build_parser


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

    args = parser.parse_args(
        ["route-inventory", "--output", "docs/api-route-inventory.md"]
    )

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

    args = parser.parse_args(
        ["reset-local-schema", "--i-understand-data-loss", "--bootstrap"]
    )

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

    args = parser.parse_args(
        ["background-maintenance-daemon", "--max-run-seconds", "0.1"]
    )

    assert args.command == "background-maintenance-daemon"
    assert args.max_run_seconds == 0.1
    assert args.respect_enabled_env is False


def test_parser_includes_storage_audit_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        ["storage-audit", "--prefix", "get-artifacts/", "--limit", "5"]
    )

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


def test_parser_includes_periodic_run_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["periodic-run", "--max-tasks", "3"])
    assert args.command == "periodic-run"
    assert args.max_tasks == 3
    assert not hasattr(args, "timeout_seconds")
    assert not hasattr(args, "no_progress_timeout_seconds")
