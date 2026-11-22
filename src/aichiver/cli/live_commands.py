"""Encode product operations for the application's HTTP API."""

from __future__ import annotations

from argparse import Namespace
import json

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError

_REQUESTS = {
    "readiness-snapshot": ("GET", "/api/readiness", lambda _args: None),
    "topic-summary": ("GET", "/api/frontier/summary", lambda _args: None),
    "archive-url": ("POST", "/api/archive/captures", lambda args: {
        "url": args.url, "method": args.method, "body": args.body,
        "content_type": args.content_type, "proxy_url": args.proxy_url,
    }),
    "seed-topic": ("POST", "/api/operator/topic/seed", lambda args: {"reset": args.reset}),
    "periodic-run": ("POST", "/api/operator/periodic/run", lambda args: {"max_tasks": args.max_tasks}),
    "run-topic": ("POST", "/api/operator/topic/run", lambda args: {
        "seed": not args.no_seed, "reset": args.reset, "max_iterations": args.max_iterations,
    }),
}
LIVE_COMMANDS = frozenset(_REQUESTS)


def run_live_command(args: Namespace) -> None:
    command = args.command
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


def _request(args: Namespace) -> tuple[str, str, dict[str, object] | None, float]:
    method, path, build_payload = _REQUESTS[args.command]
    payload = build_payload(args)
    seconds = 30.0 if payload is None else args.max_seconds
    if payload is not None:
        payload["max_seconds"] = seconds
    return method, path, payload, seconds


__all__ = ["LIVE_COMMANDS", "run_live_command"]
