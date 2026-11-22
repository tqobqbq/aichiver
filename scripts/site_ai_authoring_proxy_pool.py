#!/usr/bin/env python3
"""Run one ordinary command through a host-configured Site-AI proxy route."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path


_SOURCE_ROOT = Path(__file__).resolve().parent.parent / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from aichiver.infra.proxy_pool import parse_proxy_pool


POOL_ENV = "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"
_ROUTE_ENV_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_NO_PROXY_ENV_NAMES = ("NO_PROXY", "no_proxy")


class ProxyPoolError(ValueError):
    """The host proxy-pool input or requested route is invalid."""


def load_routes() -> dict[str, str]:
    try:
        return parse_proxy_pool(os.environ.get(POOL_ENV, ""))
    except ValueError as exc:
        raise ProxyPoolError(str(exc)) from exc


def _list_payload(routes: Mapping[str, str]) -> dict[str, object]:
    return {
        "routes": [
            {"name": "direct", "kind": "direct"},
            *(
                {"name": name, "kind": "proxy"}
                for name in routes
            ),
        ],
    }


def _command_environment(route: str | None) -> dict[str, str]:
    environment = dict(os.environ)
    for name in (*_ROUTE_ENV_NAMES, *_NO_PROXY_ENV_NAMES):
        environment.pop(name, None)
    if route is not None:
        for name in _ROUTE_ENV_NAMES:
            environment[name] = route
        for name in _NO_PROXY_ENV_NAMES:
            environment[name] = ""
    # The selected command only needs the transport variables above.  Do not
    # propagate the pool descriptor itself into arbitrary child processes:
    # this keeps route configuration from being copied into generated logs or
    # accidentally treated as application input.  The proxy-pool process has
    # already parsed it before this environment is constructed.
    environment.pop(POOL_ENV, None)
    return environment


def _select_route(name: str, routes: Mapping[str, str]) -> str | None:
    if name == "direct":
        return None
    try:
        return routes[name]
    except KeyError:
        raise ProxyPoolError(f"unknown proxy route: {name}") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List Site-AI egress routes or run one command through a selected route."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("list", help="Print the currently configured routes as JSON")
    run = subparsers.add_parser("run", help="Execute a command through one route")
    run.add_argument("--route", required=True, help="Route name from the list command")
    run.add_argument("argv", nargs=argparse.REMAINDER)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        routes = load_routes()
        if args.command == "list":
            print(
                json.dumps(
                    _list_payload(routes),
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            return 0
        command = list(args.argv)
        if command and command[0] == "--":
            command = command[1:]
        if not command:
            raise ProxyPoolError("run requires a command after --")
        route = _select_route(str(args.route), routes)
        try:
            os.execvpe(command[0], command, _command_environment(route))
        except OSError as exc:
            # Keep command lookup/exec failures in the same concise protocol
            # as configuration failures.  A full traceback adds no useful
            # evidence to a model-owned shell turn and may disclose host
            # paths from the underlying exception.
            detail = exc.strerror or type(exc).__name__
            raise ProxyPoolError(
                f"command could not be executed: {detail}"
            ) from None
    except ProxyPoolError as exc:
        print(f"proxy-pool error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
