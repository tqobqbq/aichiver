#!/usr/bin/env python3
"""Run one ordinary command through a host-configured Site-AI proxy route."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit


POOL_ENV = "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"
_ROUTE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_PROXY_ENV_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
)


class ProxyPoolError(ValueError):
    """The host proxy-pool input or requested route is invalid."""


@dataclass(frozen=True, slots=True)
class ProxyRoute:
    name: str
    url: str


def load_routes(environment: Mapping[str, str] | None = None) -> tuple[ProxyRoute, ...]:
    source = os.environ if environment is None else environment
    raw = str(source.get(POOL_ENV, "")).strip() or '{"routes":[]}'
    if len(raw.encode("utf-8")) > 64 * 1024:
        raise ProxyPoolError("proxy pool configuration is too large")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProxyPoolError("proxy pool configuration must be JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {"routes"}:
        raise ProxyPoolError("proxy pool configuration is malformed")
    values = payload.get("routes")
    if not isinstance(values, list) or len(values) > 32:
        raise ProxyPoolError("proxy pool routes are malformed")
    routes: list[ProxyRoute] = []
    names: set[str] = set()
    for value in values:
        if not isinstance(value, dict) or set(value) != {"name", "url"}:
            raise ProxyPoolError("proxy pool route is malformed")
        name = value.get("name")
        url = value.get("url")
        if (
            type(name) is not str
            or _ROUTE_NAME.fullmatch(name) is None
            or name == "direct"
            or name in names
            or type(url) is not str
            or not url
            or url != url.strip()
            or any(
                ord(character) < 0x20 or ord(character) == 0x7F
                for character in url
            )
        ):
            raise ProxyPoolError("proxy pool route is malformed")
        # ``urlsplit`` raises ValueError for malformed bracketed IPv6 hosts
        # and a few other authority forms.  Convert that into the same bounded
        # host-facing error as the remaining route checks; a model-owned
        # command must never receive a Python traceback from pool parsing.
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise ProxyPoolError("proxy pool route URL is invalid") from exc
        if (
            parsed.scheme not in {"http", "https", "socks5", "socks5h"}
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ProxyPoolError("proxy pool route URL is invalid")
        try:
            parsed.port
        except ValueError as exc:
            raise ProxyPoolError("proxy pool route URL is invalid") from exc
        routes.append(ProxyRoute(name=name, url=url))
        names.add(name)
    return tuple(routes)


def _list_payload(routes: tuple[ProxyRoute, ...]) -> dict[str, object]:
    return {
        "routes": [
            {"name": "direct", "kind": "direct"},
            *(
                {"name": route.name, "kind": "proxy"}
                for route in routes
            ),
        ],
    }


def _command_environment(route: ProxyRoute | None) -> dict[str, str]:
    environment = dict(os.environ)
    for name in _PROXY_ENV_NAMES:
        environment.pop(name, None)
    if route is not None:
        for name in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        ):
            environment[name] = route.url
        environment["NO_PROXY"] = ""
        environment["no_proxy"] = ""
    # The selected command only needs the transport variables above.  Do not
    # propagate the pool descriptor itself into arbitrary child processes:
    # this keeps route configuration from being copied into generated logs or
    # accidentally treated as application input.  The proxy-pool process has
    # already parsed it before this environment is constructed.
    environment.pop(POOL_ENV, None)
    return environment


def _select_route(name: str, routes: tuple[ProxyRoute, ...]) -> ProxyRoute | None:
    if name == "direct":
        return None
    for route in routes:
        if route.name == name:
            return route
    raise ProxyPoolError(f"unknown proxy route: {name}")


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
