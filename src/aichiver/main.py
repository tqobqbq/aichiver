from __future__ import annotations

from argparse import ArgumentParser, Namespace
from collections.abc import Callable
from typing import TYPE_CHECKING

from aichiver.cli.live_commands import LIVE_COMMANDS, run_live_command
from aichiver.cli.parser import build_parser

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from aichiver.infra.postgres_locks import CoordinatorLeadership


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    handlers = {
        **dict.fromkeys(LIVE_COMMANDS, lambda: run_live_command(args)),
        "serve": lambda: _serve(args, parser),
        "print-config": lambda: _offline("run_print_config", args),
        "route-inventory": lambda: _offline("run_route_inventory", args),
        "productization-gate": lambda: _offline("run_productization_gate", args),
        "replay-capture": lambda: _offline("run_replay_capture", args),
        "reset-local-schema": lambda: _offline("run_reset_local_schema", args, exclusive=True),
        "bootstrap": lambda: _offline("run_bootstrap", args, exclusive=True),
        "maintain": lambda: _offline("run_maintain", args, exclusive=True),
    }
    handlers[args.command]()


def _serve(args: Namespace, parser: ArgumentParser) -> None:
    from aichiver.config import get_settings, require_single_worker

    settings = get_settings()
    try:
        require_single_worker()
    except ValueError as exc:
        parser.error(str(exc))
    import uvicorn
    from aichiver.app import app
    from aichiver.infra.http_server import HTTP_OPTIONS, bound_http_socket

    host, port = args.host or settings.host, args.port or settings.port
    with bound_http_socket(host, port) as listener:
        uvicorn.run(
            app,
            host=host,
            port=port,
            fd=listener.fileno() if listener is not None else None,
            workers=1,
            reload=False,
            **HTTP_OPTIONS,
        )


def _offline(handler_name: str, args: Namespace, *, exclusive: bool = False) -> None:
    """Import offline dependencies only after command selection."""
    from aichiver.cli import offline_commands

    handler = getattr(offline_commands, handler_name)
    if not exclusive:
        handler(args)
        return
    from aichiver.db.session import SessionLocal

    if args.command == "reset-local-schema":
        offline_commands.require_reset_local_schema_confirmation(args)
    with _serve_exclusive_leadership(SessionLocal):
        handler(args)


def _serve_exclusive_leadership(session_factory: Callable[[], Session]) -> CoordinatorLeadership:
    """Take the one lock serve holds, so maintenance never races a Runtime."""
    import json
    from aichiver.infra.postgres_locks import CoordinatorLeadership, CoordinatorLeadershipUnavailable

    try:
        return CoordinatorLeadership.acquire(session_factory)
    except CoordinatorLeadershipUnavailable as exc:
        print(json.dumps({"error_kind": "maintenance_unavailable", "reason": str(exc)}))
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
