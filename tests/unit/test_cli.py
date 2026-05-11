from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

from webarchiver.main import build_parser, main


def test_parser_includes_bootstrap_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["bootstrap"])

    assert args.command == "bootstrap"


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
