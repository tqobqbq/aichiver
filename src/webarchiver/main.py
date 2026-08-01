from __future__ import annotations

import uvicorn

from webarchiver.api.app import app
from webarchiver.api.runtime import archive_service
from webarchiver.cli.operator_commands import (
    run_ai_provider_smoke,
    run_ai_provider_status,
    run_ai_response_cache_clear,
    run_ai_response_cache_maintenance,
    run_background_maintenance,
    run_codec_hot_path_profile,
    run_generate_multipart_boundary,
    run_generate_secret_key,
    run_print_config,
    run_productization_gate,
    run_readiness_snapshot,
    run_reset_local_schema,
    run_route_inventory,
    run_schema_drift_check,
    run_script_doctor,
    run_site_ai_agent_preflight,
    run_storage_audit,
    run_storage_health,
    run_validate_config,
    run_worker_preflight,
)
from webarchiver.cli.workflow_commands import (
    run_archive_url,
    run_bootstrap,
    run_frontier_loop,
    run_mine_topic_terms_content,
    run_plan_run,
    run_provision_site_ai_role,
    run_replay_capture,
    run_seed_topic,
    run_topic,
    run_topic_summary,
)
from webarchiver.cli.parser import build_parser
from webarchiver.settings import get_settings





def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    _load_runtime_overrides()
    settings = get_settings()

    command_handlers = {
        "print-config": lambda: run_print_config(settings),
        "validate-config": lambda: run_validate_config(settings),
        "route-inventory": lambda: run_route_inventory(args),
        "ai-provider-status": run_ai_provider_status,
        "ai-provider-smoke": lambda: run_ai_provider_smoke(args),
        "ai-response-cache-maintenance": lambda: run_ai_response_cache_maintenance(args),
        "ai-response-cache-clear": lambda: run_ai_response_cache_clear(args),
        "productization-gate": run_productization_gate,
        "schema-drift-check": run_schema_drift_check,
        "reset-local-schema": lambda: run_reset_local_schema(args, archive_service=archive_service),
        "generate-secret-key": run_generate_secret_key,
        "generate-multipart-boundary": run_generate_multipart_boundary,
        "readiness-snapshot": run_readiness_snapshot,
        "bootstrap": lambda: run_bootstrap(archive_service=archive_service),
        "provision-site-ai-role": run_provision_site_ai_role,
        "archive-url": lambda: run_archive_url(args, archive_service=archive_service),
        "replay-capture": lambda: run_replay_capture(args, archive_service=archive_service),
        "seed-topic": lambda: run_seed_topic(args, archive_service=archive_service),
        "frontier-loop": lambda: run_frontier_loop(args, archive_service=archive_service),
        "plan-run": lambda: run_plan_run(args),
        "topic-summary": run_topic_summary,
        "mine-topic-terms-content": lambda: run_mine_topic_terms_content(args),
        "run-topic": lambda: run_topic(args, archive_service=archive_service),
        "background-maintenance-daemon": lambda: run_background_maintenance(args, parser),
        "codec-hot-path-profile": lambda: run_codec_hot_path_profile(args, parser),
        "script-doctor": lambda: run_script_doctor(args),
        "storage-audit": lambda: run_storage_audit(args),
        "storage-health": lambda: run_storage_health(args),
        "worker-preflight": lambda: run_worker_preflight(args, settings),
        "site-ai-agent-preflight": run_site_ai_agent_preflight,
        "serve": lambda: uvicorn.run(app, host=args.host or settings.host, port=args.port or settings.port),
    }
    handler = command_handlers.get(args.command)
    if handler is None:
        parser.error(f"Unknown command: {args.command}")
    handler()


def _load_runtime_overrides() -> None:
    """Activate DB overlays before a CLI command snapshots process settings."""
    from webarchiver.application.runtime_settings import apply_runtime_overrides
    from webarchiver.db.session import SessionLocal

    try:
        with SessionLocal() as db:
            apply_runtime_overrides(db, activate_restart_required=True)
    except Exception:
        # Commands such as bootstrap and config diagnostics must remain usable
        # before the database or runtime_settings table exists.
        return

    from webarchiver.api.runtime import refresh_restart_bound_services

    refresh_restart_bound_services()


if __name__ == "__main__":
    main()
