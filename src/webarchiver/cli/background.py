from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from webarchiver.cli.output import _sanitize_public_payload


def run_background_maintenance_daemon(
    *,
    max_run_seconds: float | None = None,
    force_enabled: bool = True,
    service: object | None = None,
    service_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    return asyncio.run(
        _run_background_maintenance_daemon_async(
            max_run_seconds=max_run_seconds,
            force_enabled=force_enabled,
            service=service,
            service_factory=service_factory,
            sleep_fn=sleep_fn,
        )
    )

async def _run_background_maintenance_daemon_async(
    *,
    max_run_seconds: float | None,
    force_enabled: bool,
    service: object | None,
    service_factory: Callable[[], object] | None,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, object]:
    if max_run_seconds is not None and max_run_seconds < 0:
        raise ValueError("max_run_seconds must be >= 0")
    if not isinstance(force_enabled, bool):
        raise ValueError("force_enabled must be a boolean")
    if service is None:
        if service_factory is None:
            from webarchiver.api.background_maintenance import build_default_background_maintenance_service

            service_factory = build_default_background_maintenance_service
        service = service_factory()
    config = getattr(service, "config", None)
    if force_enabled and config is not None:
        setattr(config, "enabled", True)
    status_snapshot = getattr(service, "status_snapshot")
    start = getattr(service, "start")
    stop = getattr(service, "stop")
    started_at = datetime.now(UTC)
    initial_status = _sanitize_public_payload(status_snapshot())
    status = "stopped"
    try:
        await start()
        if max_run_seconds is None:
            while True:
                await sleep_fn(3600.0)
        else:
            await sleep_fn(max_run_seconds)
        status = "stopped_after_max_run_seconds" if max_run_seconds is not None else "stopped"
    except KeyboardInterrupt:
        status = "interrupted"
    finally:
        await stop()
    stopped_at = datetime.now(UTC)
    final_status = _sanitize_public_payload(status_snapshot())
    return {
        "profile": "background-maintenance-daemon-run-v1",
        "status": status,
        "force_enabled": force_enabled,
        "max_run_seconds": max_run_seconds,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "initial_background_maintenance": initial_status,
        "final_background_maintenance": final_status,
        "limitations": [
            "single_process_background_maintenance_daemon",
            "reuses_background_maintenance_service_loops",
            "not_leader_election",
            "not_distributed_worker_cluster",
            "not_exactly_once_worker_runtime",
        ],
    }

__all__ = ["run_background_maintenance_daemon"]
