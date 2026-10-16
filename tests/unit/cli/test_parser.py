from __future__ import annotations

from aichiver.cli.parser import build_parser
import pytest


def test_parser_includes_bootstrap_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["bootstrap"])

    assert args.command == "bootstrap"


def test_parser_includes_route_inventory_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["route-inventory"])

    assert args.command == "route-inventory"


def test_parser_includes_productization_gate_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["productization-gate"])

    assert args.command == "productization-gate"


def test_parser_includes_reset_local_schema_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        ["reset-local-schema", "--i-understand-data-loss", "--bootstrap"]
    )

    assert args.command == "reset-local-schema"
    assert args.i_understand_data_loss is True
    assert args.bootstrap is True


def test_parser_includes_readiness_snapshot_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["readiness-snapshot"])

    assert args.command == "readiness-snapshot"


def test_parser_excludes_retired_commands(capsys) -> None:
    parser = build_parser()

    for command in (
        "frontier-loop",
        "ai-response-cache-maintenance",
        "ai-response-cache-clear",
        "background-maintenance-daemon",
        "codec-hot-path-profile",
        "generate-secret-key",
        "script-doctor",
        "mine-topic-terms-content",
    ):
        try:
            parser.parse_args([command])
        except SystemExit as exc:
            assert exc.code == 2
        else:  # pragma: no cover - assertion clarity
            raise AssertionError(f"legacy command {command!r} is still registered")

    assert "invalid choice" in capsys.readouterr().err


def test_parser_run_topic_has_bounded_product_parameters() -> None:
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


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
@pytest.mark.parametrize("command", ["seed-topic", "periodic-run", "run-topic"])
def test_live_workflows_require_a_finite_positive_deadline(command: str, value: str) -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args([command, "--max-seconds", value])
    assert raised.value.code == 2


def test_capture_export_uses_the_explicit_offline_command() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit) as raised:
        parser.parse_args(["archive-url", "https://example.com/", "--save-render", "capture.html"])
    assert raised.value.code == 2
    args = parser.parse_args(["replay-capture", "--id", "7", "--output", "capture.html"])
    assert args.output == "capture.html"


def test_parser_includes_maintain_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["maintain"])

    assert args.command == "maintain"
