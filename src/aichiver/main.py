from __future__ import annotations


from aichiver.cli.live_commands import LIVE_COMMANDS, run_live_command
from aichiver.cli.parser import build_parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command in LIVE_COMMANDS:
        run_live_command(args)
        return

    from aichiver.config import get_settings, require_single_worker

    if args.command == "serve":
        settings = get_settings()
        try:
            require_single_worker()
        except ValueError as exc:
            parser.error(str(exc))
        import uvicorn
        from aichiver.app import app

        uvicorn.run(
            app,
            host=args.host or settings.host,
            port=args.port or settings.port,
            workers=1,
            reload=False,
        )
        return

    from aichiver.cli import operator_commands as operator

    local_handlers = {
        "print-config": lambda: operator.run_print_config(get_settings()),
        "route-inventory": operator.run_route_inventory,
    }
    handler = local_handlers.get(args.command)
    if handler is not None:
        handler()
        return
    _run_database_command(args, parser)


def _run_database_command(args: object, parser: object) -> None:
    """Offline reads and stopped-server maintenance never build a Runtime."""

    from aichiver.cli import operator_commands as operator
    from aichiver.cli import workflow_commands as workflow
    from aichiver.db.session import SessionLocal, get_default_engine

    command = getattr(args, "command")
    if command in {"reset-local-schema", "bootstrap", "maintain"}:
        if command == "reset-local-schema":
            operator.require_reset_local_schema_confirmation(args)
        with _serve_exclusive_leadership(SessionLocal):
            if command == "maintain":
                workflow.run_maintain(session_factory=SessionLocal)
                return
            from aichiver.infra.database_maintenance import migration_bootstrap_lock

            if command == "reset-local-schema":
                operator.run_reset_local_schema(args)
            else:
                with get_default_engine().connect() as connection:
                    with migration_bootstrap_lock(connection):
                        workflow.run_bootstrap(session_factory=SessionLocal)
        return

    handlers = {
        "productization-gate": operator.run_productization_gate,
        "replay-capture": lambda: workflow.run_replay_capture(args, session_factory=SessionLocal),
    }
    handler = handlers.get(command)
    if handler is None:
        parser.error(f"Unknown command: {command}")
    handler()


def _serve_exclusive_leadership(session_factory: object) -> object:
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
