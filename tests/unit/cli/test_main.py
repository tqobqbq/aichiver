from __future__ import annotations

import json

import sys

from unittest.mock import patch

from aichiver.main import main

from aichiver.config import Settings


def test_main_print_config_redacts_sensitive_values(capsys) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://main:db-secret@localhost/db",
        operator_authorization="Bearer operator-secret",
    )

    with (
        patch.object(sys, "argv", ["aichiver", "print-config"]),
        patch(
            "aichiver.config.get_settings",
            return_value=settings,
        ),
    ):
        main()

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["database_url"] == "[REDACTED]"
    assert payload["host"] == "0.0.0.0"
    assert "db-secret" not in output
    assert "operator-secret" not in output


def test_main_route_inventory_prints_markdown(capsys) -> None:
    with (
        patch.object(sys, "argv", ["aichiver", "route-inventory"]),
        patch(
            "aichiver.cli.operator_commands.route_inventory",
            return_value="# inventory\n",
        ) as inventory,
    ):
        main()

    inventory.assert_called_once()
    assert capsys.readouterr().out == "# inventory\n"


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


def test_main_productization_gate_prints_gate_and_exits_zero_when_ready(capsys) -> None:
    gate = {
        "profile": "aichiver-productization-gate-v4",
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


def test_main_productization_gate_exits_nonzero_when_gate_not_ready(capsys) -> None:
    gate = {
        "profile": "aichiver-productization-gate-v4",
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
