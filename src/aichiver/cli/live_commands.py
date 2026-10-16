"""Encode product operations for the application's HTTP API."""

from __future__ import annotations

import json

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError

LIVE_COMMANDS = frozenset(
    {
        "archive-url",
        "seed-topic",
        "periodic-run",
        "run-topic",
        "readiness-snapshot",
        "topic-summary",
    }
)


def run_live_command(args: object) -> None:
    command = getattr(args, "command")
    try:
        method, path, payload, seconds = _request(args)
        with OperatorHttpClient.from_environment() as client:
            result = client.request(
                method, path, payload=payload, operation_seconds=seconds
            )
    except OperatorHttpError as exc:
        print(json.dumps(exc.payload, indent=2, sort_keys=True))
        raise SystemExit(exc.exit_code) from exc
    except ValueError as exc:
        print(
            json.dumps(
                {"error_kind": "invalid_operator_request", "reason": str(exc)},
                indent=2,
                sort_keys=True,
            )
        )
        raise SystemExit(2) from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    if command == "readiness-snapshot" and not _execution_ready(result):
        raise SystemExit(1)


def _execution_ready(snapshot: object) -> bool:
    """Fail closed unless ``GET /api/readiness`` reports execution as ready."""

    summary = snapshot.get("execution_readiness") if isinstance(snapshot, dict) else None
    return isinstance(summary, dict) and summary.get("status") == "ready"


def _request(args: object) -> tuple[str, str, dict[str, object] | None, float]:
    command = getattr(args, "command")
    if command == "readiness-snapshot":
        return "GET", "/api/readiness", None, 30.0
    if command == "topic-summary":
        return "GET", "/api/frontier/summary", None, 30.0
    seconds = float(getattr(args, "max_seconds"))
    if command == "archive-url":
        return "POST", "/api/archive/captures", {
            "url": getattr(args, "url"),
            "method": getattr(args, "method"),
            "body": getattr(args, "body"),
            "content_type": getattr(args, "content_type"),
            "proxy_url": getattr(args, "proxy_url"),
            "max_seconds": seconds,
        }, seconds
    if command == "seed-topic":
        return "POST", "/api/operator/topic/seed", {
            "reset": getattr(args, "reset"),
            "max_seconds": seconds,
        }, seconds
    if command == "periodic-run":
        return "POST", "/api/operator/periodic/run", {
            "max_tasks": getattr(args, "max_tasks"),
            "max_seconds": seconds,
        }, seconds
    if command == "run-topic":
        seed = not getattr(args, "no_seed")
        reset = getattr(args, "reset")
        return "POST", "/api/operator/topic/run", {
            "seed": seed,
            "reset": reset,
            "max_iterations": getattr(args, "max_iterations"),
            "max_seconds": seconds,
        }, seconds
    raise ValueError(f"unsupported operator command: {command}")


__all__ = ["LIVE_COMMANDS", "run_live_command"]
