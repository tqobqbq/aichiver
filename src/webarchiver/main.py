from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace

import uvicorn

from webarchiver.cli.operator_commands import (
    run_ai_provider_smoke,
    run_ai_provider_status,
    run_ai_response_cache_clear,
    run_ai_response_cache_maintenance,
    run_background_maintenance,
    run_database_status,
    run_generate_multipart_boundary,
    run_generate_secret_key,
    run_print_config,
    run_productization_gate,
    require_reset_local_schema_confirmation,
    run_readiness_snapshot,
    run_reset_local_schema,
    run_route_inventory,
    run_schema_drift_check,
    run_site_ai_agent_preflight,
    run_storage_audit,
    run_storage_health,
    run_validate_config,
)
from webarchiver.cli.workflow_commands import (
    run_archive_url,
    run_bootstrap,
    run_frontier_loop,
    run_mine_topic_terms_content,
    run_plan_run,
    run_replay_capture,
    run_seed_topic,
    run_topic,
    run_topic_summary,
)
from webarchiver.cli.parser import build_parser
from webarchiver.db.access import (
    build_project_database_runtime,
    project_execution_scope,
    project_session_scope,
)
from webarchiver.settings import get_settings


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    settings = get_settings()

    db_free_handlers: dict[str, Callable[[], None]] = {
        "print-config": lambda: run_print_config(settings),
        "validate-config": lambda: run_validate_config(settings),
        "route-inventory": lambda: run_route_inventory(args),
        "ai-provider-status": run_ai_provider_status,
        "ai-provider-smoke": lambda: run_ai_provider_smoke(args),
        "ai-response-cache-maintenance": lambda: run_ai_response_cache_maintenance(args),
        "ai-response-cache-clear": lambda: run_ai_response_cache_clear(args),
        "generate-secret-key": run_generate_secret_key,
        "generate-multipart-boundary": run_generate_multipart_boundary,
        "site-ai-agent-preflight": run_site_ai_agent_preflight,
    }
    handler = db_free_handlers.get(args.command)
    if handler is not None:
        handler()
        return
    if args.command == "serve":
        from webarchiver.api.app import app

        uvicorn.run(
            app,
            host=args.host or settings.host,
            port=args.port or settings.port,
        )
        return
    if args.command in _DATABASE_ONLY_COMMANDS:
        _run_database_command(args, parser)
        return
    asyncio.run(_run_runtime_command(args, parser))


_DATABASE_ONLY_COMMANDS = frozenset(
    {
        "productization-gate",
        "database-status",
        "schema-drift-check",
        "reset-local-schema",
        "readiness-snapshot",
        "bootstrap",
        "archive-url",
        "replay-capture",
        "seed-topic",
        "topic-summary",
        "mine-topic-terms-content",
        "storage-audit",
        "storage-health",
    }
)


def _run_database_command(args: object, parser: object) -> None:
    """Run schema-independent commands without Git/cgroup/reconciler setup."""

    from webarchiver.application.archive_service import ArchiveService
    from webarchiver.application.runtime_settings import apply_runtime_overrides
    from webarchiver.db.session import SessionLocal

    command = getattr(args, "command", None)
    if command == "reset-local-schema":
        require_reset_local_schema_confirmation(args)
    with build_project_database_runtime() as database_runtime:
        if command == "reset-local-schema":
            with database_runtime.maintenance_scope(
                recover_on_success=bool(getattr(args, "bootstrap")),
            ) as _scope:
                run_reset_local_schema(
                    args,
                    archive_service=ArchiveService(),
                )
            return

        if command == "bootstrap":
            archive_service = ArchiveService()
            runtime = SimpleNamespace(
                execution=database_runtime.execution,
                archive_service=archive_service,
            )
            with database_runtime.maintenance_scope() as scope:
                run_bootstrap(
                    runtime=runtime,
                    session_factory=SessionLocal,
                    execution_scope=scope,
                )
            return

        if command in {"archive-url", "seed-topic"}:
            with project_session_scope(database_runtime.execution) as (db, _scope):
                apply_runtime_overrides(db, activate_restart_required=True)

        simple_runtime = SimpleNamespace(
            execution=database_runtime.execution,
            archive_service=ArchiveService(),
        )
        direct_handlers: dict[str, Callable[[], None]] = {
            "productization-gate": run_productization_gate,
            "database-status": run_database_status,
            "schema-drift-check": run_schema_drift_check,
            "readiness-snapshot": run_readiness_snapshot,
            "storage-audit": lambda: run_storage_audit(args),
            "storage-health": lambda: run_storage_health(args),
        }
        direct = direct_handlers.get(command)
        if direct is not None:
            with project_execution_scope(database_runtime.execution):
                direct()
            return

        workflow_handlers: dict[str, Callable[[], None]] = {
            "archive-url": lambda: run_archive_url(
                args,
                runtime=simple_runtime,
                session_factory=SessionLocal,
            ),
            "replay-capture": lambda: run_replay_capture(
                args,
                runtime=simple_runtime,
                session_factory=SessionLocal,
            ),
            "seed-topic": lambda: run_seed_topic(
                args,
                runtime=simple_runtime,
                session_factory=SessionLocal,
            ),
            "topic-summary": lambda: run_topic_summary(
                runtime=simple_runtime,
                session_factory=SessionLocal,
            ),
            "mine-topic-terms-content": lambda: run_mine_topic_terms_content(
                args,
                runtime=simple_runtime,
                session_factory=SessionLocal,
            ),
        }
        handler = workflow_handlers.get(command)
        if handler is None:
            parser.error(f"Unknown command: {command}")
        handler()


async def _run_runtime_command(args: object, parser: object) -> None:
    """Run one CLI command inside the sole production runtime lifecycle."""

    from webarchiver.api.runtime import SiteAiRuntimeManager

    manager = SiteAiRuntimeManager()
    await manager.start()
    try:
        runtime = manager.require_runtime()
        await asyncio.to_thread(_dispatch_runtime_command, args, parser, runtime)
    finally:
        await manager.stop()


def _dispatch_runtime_command(args: object, parser: object, runtime: object) -> None:
    from webarchiver.db.session import SessionLocal

    command = getattr(args, "command", None)
    if command == "background-maintenance-daemon":
        run_background_maintenance(
            args,
            parser,
            frontier_runner=runtime.frontier_runner,
        )
        return

    workflow_handlers: dict[str, Callable[[], None]] = {
        "frontier-loop": lambda: run_frontier_loop(
            args,
            runtime=runtime,
            session_factory=SessionLocal,
        ),
        "plan-run": lambda: run_plan_run(
            args,
            runtime=runtime,
            session_factory=SessionLocal,
        ),
        "run-topic": lambda: run_topic(
            args,
            runtime=runtime,
            session_factory=SessionLocal,
        ),
    }
    handler = workflow_handlers.get(command)
    if handler is None:
        parser.error(f"Unknown command: {command}")
    handler()


if __name__ == "__main__":
    main()
